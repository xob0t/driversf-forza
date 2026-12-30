# Assembling vehicle hierarchies

[UPVH](upvh.md) describes the format and [damage](damage.md) covers
the transform stack and panel bindings. The [default build](host-free.md)
uses the single-template generator below. The earlier donor replays test
individual parts of the writer in `formats/upvh_writer.py`.

## Reproduce

Use an existing batch's `work` directory. The survey reads each full entry
directly, including in a packages-only build. For the source replay it also
needs the corresponding work reports, cached carbins and game databases.

```powershell
New-Item -ItemType Directory -Force out/hierarchy
uv run python tools/re/upvh_survey.py --json out/hierarchy/vanilla.json
uv run python tools/re/upvh_survey.py --work out/build/work --source --jobs 3 --json out/hierarchy/replay.json
uv run python -m tests upvh_writer
```

Omit `--source` for the binary checks alone. Repeat `--car NAME` for a
subset of the port chunks. A structural failure aborts the survey. The
JSON records comparisons and uncovered source cases per vehicle.

## Round trip

Each node owns the record, its indexed entries, its collision model
and its ordered children. Flattening writes the record count, subtree sizes,
wheel-descendant bit, nine table counts and indices (with markers as `u8` at
`+0x28` per `00890326`), both animation counts, and the PDL header, lengths
and record offsets. Hinge pops and the direct type-1 child bit come from
`upvh.tree_fields` **after** assigning hinges. Part UIDs are written in
swapped order.

With `derive_flags=True` (and host-free constructors `make_header` and
`make_record`), `Tree.encode()` also derives the full confirmed-static 32-bit
`+0x0C` descendant bitmask (`upvh.subtree_masks`: bit `d.type - 1` plus bit 30
for any hinged descendant, 10,959/10,959 vanilla exact), syncs `+0x10` bit 2
(`FLAG_HAS_MIRROR`) with `"mirrors" in node.entries`, and clears load-time
damage-zone bits 22..23 (`0088E401..0088E439`). `upvh.tree_fields` bit 0 is
aligned with `upvh.subtree_masks` (strict type-1 descendant rather than direct
child only), and `upvh.parse` reads header `+0x28` as `u8` markers (skipping
`+0x29` optional count per `00890326`), so `Tree.decode(Tree.encode(derive_flags=True))`
round-trips cleanly on all valid trees including `body -> marker -> part` chains.
Rebuilding all 150 vanilla hierarchies from scratch with `make_header` +
`make_record` + `encode(preserve_indices=True, derive_flags=True)` (zero host
template bytes) matches every confirmed-static runtime-read header and record
byte across all 10,959 vanilla records (`tests/test_upvh_writer.py`). Default
`encode()` (with `derive_flags=False`) preserves existing template bits for
compatibility with incremental passes (`generated_lights._invariants`).

The check compares the complete UPVH with the original bytes. It also
resolves record UIDs against the full MODL, rewrites every table in
preorder, reads it back, compares owned entries, collisions and animation
ranges per record, and checks that a second rewrite is stable.

| Input | Vehicles identical with original indices | Identical with preorder indices | Records | Bound PDL models | Animated vehicles / tracks |
| --- | ---: | ---: | ---: | ---: | ---: |
| PC 1.04 | 150/150 | 150 | 10,959 | 3,612 | 13 / 23 |
| Ports at `9e7c2aa0` | 721/721 | 45 | 54,155 | 17,022 | 59 / 98 |

All nine tables are permutations in every port. LOD links on 635 cars,
hinges on 567, markers on 324 and gauges on four depart from preorder.
These sets overlap. Existing edits can append a table entry and insert
its owner earlier in the tree. Comparing table bytes alone would miss
which record actually uses that entry.

- `Tree.decode(data).encode()` writes tables in preorder. Use it for a
  tree under construction, before handing out indices.
- `encode(preserve_indices=True)` retains existing permutations. For a
  partial edit use e.g. `encode(reindex={"markers"})`. Every other table
  must still have indices 0 through count minus one, exactly once.
- Each node's `record.index` is its source index. Read the result again
  after edits. Attach through the final parent node, never a record number
  captured before inserting hubs, remounting mirrors or adding gauges.
  Plan any light IDs before emitting s9 byte 2. Keep lights first under
  parts, followed by gauges under role 185.

## Exceptions and boundaries

- Every referenced collision model starts at the next model boundary in
  reverse record order. On 273 the root points at offset 2,464, followed
  by a trailing model at 2,960, both relative to PDL+16. Static RE confirms
  that 2,960 is not unreferenced: record 29 (role 41 mirror) points to it
  via `+0x38` (`i32` alternate/damaged PDL collision offset, read at
  `00883904`, `0089B1CD`, `0089B7A0`, `0089C7CA`, `0089D635`), the sole
  non-`-1` value in the 150-car fleet (and the sole non-identity `body[+0x50]`
  matrix). All 24 models survive in `trailing_models`.
- The three outer headlights of nested same-role pairs on 210 and 217
  have +0x18 = 1 where the hinge stack predicts zero. Preserve these
  imported exceptions. Never infer an extra pop for a new headlight.
- Record +0x28/+0x29 selects a range of descriptors. DSF reads separate
  u16 counts at +0x2E for descriptors and +0x26 for keys (00890377,
  00890386). Both entries occupy 16 bytes. The writer stores the two tables
  separately. Stock has four keys per descriptor. A detached range may leave
  unreferenced tracks.
  Preserve the entire blob and reject overlapping or out-of-range bindings.
  The measured build predates #825. After splitting the tables,
  the preserving rewrite again matched all 150 stock and 721 port payloads
  byte for byte (out/hierarchy/replay.json). The synthetic 4+2 track adds
  112 bytes before lights, with and without a binding. The suffix, including
  PDL, is identical in both cases.
- s9 bytes 0 and 1 index 32 transforms and 64 panel data entries. The
  largest observed indices are 26 and 31 in vanilla, 28 and 33 in ports.
  Part transforms are consecutive when present. Panel numbers advance
  by zero or one, starting at zero. 21 vanilla vehicles and 56 ports
  share a panel index. All 871 vehicles reference shared wheel geometry.
  Keep distinct nodes even when they refer to the same MODL part.
- Reordering a mirror past a higher numbered part crashed
  `forceOpenPanels` in `vm2-20261029-030631`. A door retaining bit 0
  without a part child crashed on the Devon in `vm1-20261029-024550`.
  Synthetic tests reject out-of-order indices and stale input, and move
  a mirror off a hinged door to check the +0x0C bits and both pops.
  The writer preserves +0x0E bit 0, including 120 stale flags on 65 ports.
  Light integration must recompute this ancestor flag after moving lamps
  (#829, #832).
  Moving past another slot still requires rebinding every affected vertex
  buffer (#269). The writer deliberately rejects that edit.

## Source replay

The experiment rebuilds selected fields on a vanilla tree in memory and
compares them offline with ports built by the same conversion rules.
This checks reproducibility. Physical placement and in-game behaviour
still require independent verification.

**Wheels.** Use the cached wheel mesh, `car_dims`, Data_Car tyre sizes and
the donor's axle midpoint and mean hub height. Repeat the float32 hub write
before applying the final VO3D rest offsets, as in `settle_wheels`. For
the 341 cars sharing one wheel part across axles use the drawn front tyre
size on both axles. The other 380 use separate front and rear parts. The
split decision comes from the built MODL bindings. Each type-2 hinge pivot
coincides with its wheel hub. Each single 0x901 cylinder gets half-width x,
radius y and bounding radius sqrt(x² + 2y²), as in [Tyres in the
road](wheels.md#tyres-in-the-road). The full wheel, hinge and PDL model
bytes match on **2,884/2,884** wheels each. Rotations, hinge parameters,
primitive frames and flags are carried through. Wheel rigid bodies,
knuckles, panel boxes and the hull still need their own generation rules.

**Existing exhaust mounts.** Use `exhaust.find_tips` and its quaternion
convention. Write one type-3 role-77 leaf per opening in x order, keeping
the original anchor order when counts agree. When counts differ, only
replace a single contiguous run under one parent. Four slots fit between
spec+0x39A0 and +0x3A50 in FUN_0088E310. The writer rejects a fifth.

Of 721 ports, 471 could be compared this way. 458 reproduce the ordered
parent types, roles and complete marker payloads. On 211 others a change
in count spans multiple parents, 18 have anchors but no source tip, and
21 lack an anchor. The 13 differences among the 471 are significant for
integration.

- The converter splits wide tips on `ALF_155_92`, both AMR Lolas,
  both Audi R10s, `LAM_LP6704SV_10`, `LAM_LP7004_12`,
  `LAM_MurcielagoLP640_07`, both Reventons, `MAZ_55_787B_91` and
  `MAZ_Furai_08`. The experiment leaves the existing detector and
  converter policy alone (#529).
- `AUD_RS5_11` has the same two outlets in reverse order. Host 119
  lists its positive-x pair first. The engine sound's emitter B uses
  the first marker, so this difference cannot be dismissed.

### Ports without exhaust markers (#64)

In this build 21 ports have no marker, including 19 with detected tips.
All 289 vanilla role-77 records agree through +0x43 after excluding the
hinge pops and marker index. The last 12 bytes vary. For this in-memory
experiment only, supply a complete template from the Desanne (266),
including its opaque tail. No mode or inferred value fills those words.

1. Run the existing detector on the complete body and again per named
   exhaust section against the same surrounding geometry. Require the
   position and quaternion as written (eight float32s) to match exactly
   one section result. A match on x or a section name alone is insufficient.
2. Read the section's LOD 1 assignment in the build's damage report and
   require the same single binding everywhere that section appears.
   Resolve the pair in the finished UPVH, requiring one type-1 record
   with a body. Abort that car if any tip has no unique parent.
3. Append one leaf per tip, reindex markers only, read back the result
   and compare the multiset of final parent preorder indices, MODL UIDs
   and marker payloads.
   Temporary records never leave memory.

This assembled **30 leaves on 17 cars**, 11 under role 38, ten under
136 and nine under 15. The Pantera has four tips on two separate bodies,
the Javelin two on separate bodies, and the Eldorado two on the chassis.
The four exclusions are `BUS_TOUR_12` and `CHE_CorvetteStingray_67`
(no detected tip), `CHE_Corvette_60` (bumper outlets, no independent
exhaust section), and `CHE_CorvetteZ06_02` (one section split over
two panels). Trace each opening to its source triangles for split sections.

**Traversal caveat, #64.** The trial counted serialized leaves. At
`0088EFB4` DSF skips descendants if the dword at +0x0C is zero. Both
15/136 on 161 have zero, so its 19 leaves under those roles in the trial
would be skipped. [Exhaust mounts](exhaust-mounts.md) checks actual
reachability, local marker templates and per-triangle assignments.

**Parent controls.** In the same work reports the bus at LOD 1 assigns
`glassLHL` to both (12,16) and (11,15), and `taillightR` to (0,0).
On `NIS_GTR_12`, `bumperFa` uses (16,18) and `headlightL` (13,15).
These are independent checks on ambiguity in the lamp worker's examples.
A successful binary round trip cannot establish a lamp's physical parent.

The marker experiments above check serialization. See
[exhaust mounts](exhaust-mounts.md) and [marker readers](marker-roles.md)
for the consumer analysis and runtime checks.

## Independent panels (#823)

The caller supplies one `damage.independent.PanelGroup` per rigid motion.
Its section names come from the source mesh bindings, its pivot is in
placed DSF vehicle metres, and the tracks are local to that pivot. The
allocator does not infer movement from a name. Without a caller the
normal converter stays on its original path. A fixed wing still gets
the disabled range described in [UPVH](upvh.md#panel-animations).

Call `dmg.bind_panels(groups, seed=seed)` just after creating the damage
plan, before assigning even the first lamp triangle. On success use
`skin = dmg.panel_skin(skin)` for the regular geometry calls, including
the shadow pass. The full-only size probe needs the same allocation.
On rejection the vehicle entries, the hierarchy, the assignment maps and
shared retry caches retain their original values. A diagnostic goes to
`damage.independent_panels.fallback`. A successful report gives the
damage owner, moving pairs, hinges and full MODL part numbers.

### Ownership and ordering (confirmed-static)

* Require a unique slotted role 124 leaf under the chassis or boot,
  with its own full MODL part, body, model index, donor surface and PDL
  model. One rigid group reuses this part. Exclude it from proximity
  votes so a fixed deck or rear glass cannot acquire the new motion.
  Other groups need distinct parts. No two groups may claim a section.
* For a multi-part assembly leave the spoiler body under its existing
  parent. Each motion gets a child with a new full MODL UID, transform,
  panel-data index and hinge. The record template is vanilla 160 record
  55 under the bonnet (type 1, role 0, +10/+12 = 3/8, +2C = 0401,
  no body or collision). Keep the opaque tail from the donor. That
  record has 288 chase vertices at (18,20), none in full masks 4/8/16.
  Maximum absolute differences between rest and s12 are 0.122, 0.244
  and 0.977 mm in x/y/z. All 864 component differences fit
  within a position step (1/4096 m) plus one s12 step at that value.
  The rigid child writes the rest position in s12. The parent supplies
  the body transform through the normal hierarchy stack. The aggregate
  finest full surface feeds the existing body and box adjustment. No
  duplicate PDL models.
* Existing hinges keep their physics fields. New ones use the transverse
  +X, zero limit and zero parameter of the speed hinges on 240 and 242.
  Driver.exe 00876F20 dispatches by hinge. The source pivot must survive
  the ordinary hub and damage box edits, so resolve by pair again after
  mirror moves. Remove the superseded owner's kind 0/1 binding but keep
  the old descriptors and keys. Other bindings retain their indices.
* Insert children in preorder and shift later slots and models separately.
  Rebind s9 bytes 0 and 1 in the full, exterior and interior buffers, then
  read the donor fields again outside the retry cache. A slotless panel
  keeps slot zero. Refuse changes to previously captured cockpit or hub
  bindings. Reindex hinges and recompute pops, direct-child flags and PDL
  offsets. Check every ancestor's +0C dword for traversal by 0088E310.
  Never set bit 2 as a general traversal flag.
* Limits come from the [shader](damage.md#the-vertex-shader-confirmed-static)
  and [dispatcher](panel-playback.md). There are 32 transforms, 64 damage
  entries and 32 hinge states. The last dispatchable descriptor is 254.
  A capacity failure rejects the whole assembly before emitting geometry.

### Roster replay

With source planner `c9e30794` and allocation `a2c7f9f5`, read the original
ZIPs for the 31 in-race wing declarations in the 721-car build at
`9e7c2aa0`. Of 19 reversible speed circuits, four passed the source
planner. All four allocations resolved their part UIDs and retained
byte-identical body tables and PDL before geometric adjustment
(`out/hierarchy/roster.json`). The other 717 cars received no new binding.

These four allocations test the writer. Only the 997, SL65 and Boxster
have a native speed track on their own donor. The LFA results below
are experimental. Host 182 has no speed track, and the number of moving
parts cannot establish a deployment duration or descriptor tail. The
production planner leaves the LFA unchanged pending that evidence (#823).

| Source | LOD 1 before | New assignment |
| --- | --- | --- |
| POR_997Turbo_07 | 790 on chassis | (23,25), also used by its 124 and 92 triangles at LODs 3 and 4 |
| MER_SL65AMG_09 | 566 on chassis | (21,24), including the former boot triangles at LODs 3 and 4 |
| POR_BoxsterS_10 | 476 on spoiler | Same (22,24), new source track |
| LEX_LFA_10 | 1,202 on boot | Piston (21,23), suspension (22,24), lower (23,25), blade (24,26) |

The LFA's boot stays (19,21). Its spoiler (20,22) owns the assembly.
Bumper (21,23) moves to (25,27) and retains its body and collision model.
The new hierarchy has 24 hinges. The four-child case extends the stock
example to multiple siblings with speed tracks and full LOD geometry.

### Matched builds and damage diagnostics

The ordering before lamp assignment matters even if a lamp never touches
a wing. In a test with the donor lamp plan taken first, the old absolute
light offsets landed in the LFA's first two descriptors. Recompute lamp
assignments on the allocated hierarchy on each retry. At the end of the
damage edit, compare the full descriptor and key tables and each bound
record's identity and range. A structural read alone can miss changed
keys or exchanged bindings. Record indices can legitimately change.

Built the same five cars with GUI and packages at `d3b7f287` and in an
isolated integration (`1ca497d6`, planner `c9e30794`, order `2ef05651`,
hierarchy-specific donor lamp retry key). The 997 and LFA gained 4 and
12 KiB in the full entry. LOD choices stayed the same. Checked all full
part and part-0 triangle counts against the source groups, plus chase
and shadow. A source section absent at a LOD contributes no triangles
there, e.g. the lower LFA panel only occurs in chase in this build.
The rear bumper's hinge, body, PDL model and triangle counts stayed
identical. The RUF Rt 12 R, Bentley Continental and F40 chunks were
byte-identical. No region drew differently at rest in render_compare.

The damage CLI warns when at most 20% of part-0 vertex uses move more
than 5 mm at full crush. The 997 chase entry warned before and after
(34,559 to 35,291 of 201,285). The LFA chase entry newly warned
(40,985 to 37,379 of 199,308). Exactly 3,606 uses in chase and 786 in
full mask 4 went from boot crush to rigid linkage and blade. By pair,
the only changes were the source sections listed above, allowing for
the bumper renumbering. This costs local crush on the LFA assembly.

The merged archive's two active UPVHs matched the independent aero
probes exactly. A separate build with generated lights through
`56d7b24a` moved the 997 binding from record 72 to 64 and the LFA
bindings from 66–69 to 64–67. The 150 and 328 keys, descriptors,
hinges and bound part identities stayed byte-identical. The RUF retained
its four unbound keys on donor light fallback.

### Motion and forced damage (confirmed-runtime)

VM `vm1-20261220-201836` (baseline) and `vm1-20261220-202208`
(integration) exercised the same rear camera and game speed holds.
The LFA (01–05) and 997 (12–16) stayed down in the baseline. In the
integration both deployed at 62 mph, stayed up at 57, stowed at zero
and deployed again at 62. The fixed RUF did not deploy. In each run
the next three views applied `fullVisualDamage`, `forceOpenPanels`
and `removeAllPanels` at 62 mph. All three calls succeeded on each car.

On the LFA the blade remained raised at full crush (06), tilted up
with the boot (07) and left no visible wing or posts over the stripped
bay (08–09). The damaged boot obscures part of the linkage, so these
shots cannot establish clearance of every rod during the transition.
On the 997 the spoiler and boot are siblings on the chassis. In both
builds a blade and exposed posts remain across the bay after the boot
leaves (18–19). In the integration the blade is raised.

VM `vm2-20261220-202702` repeated those calls at rest after stowing.
The LFA linkage is visible deployed (05) and hidden stowed (07).
Crush, opening and removal (08–13) left no visible blade or supports
behind. The boot obscures the stowed parts as it leaves. The 997
(23–28) and stock 240 (38–44) both kept a stowed spoiler across the
rear as the cover left. Stock 240 has visible structure underneath
the blade. The 997's short posts appear unsupported over the open bay.

In `vm1-20261220-203043` both the 997 (14/16/19/21/24) and stock
240 (41/44/46/48/51) kept the raised wing through removal at 62 mph,
stowed at zero, deployed again at 62, held at 57 and stowed again
at zero. This checks that the retained wing still responds to speed
independently of the removed cover. The [visible support gap on the
997](https://github.com/xob0t/driversf-forza/issues/823#issuecomment-7891305658)
predates the new binding. The donor behaviour gives no reason to move
all chassis-mounted wings under the boot.

## Single-template host-free generator (`hierarchy_gen.py`, #903)

*December 2026, confirmed-runtime for the 2-car PoC.*
`src/dsfforza/convert/damage/hierarchy_gen.py` assembles a complete AWHF
hierarchy directly from a Forza car's geometry (`detect_layout` ->
`generate_hierarchy` -> `build_modl_skeleton`) using `upvh_writer.make_header`,
`make_record`, `Node`, and `Tree.encode(derive_flags=True)` — with **zero**
blind-copied header or record bytes, **zero** dead `kind=0` MODL shadow parts,
and **zero** unread donor markers (`69–76`, `92`).

- **Pluggable `RoleTemplate` separation & PR #1110 physics integration:**
  `ROLE_TEMPLATES_266` holds only the per-role structural schema (record type,
  slot/detach/mirror/hinge/body/collision/LOD-link presence, hinge axis, and
  PDL shape, verified against vanilla `266` Desanne with 0 mismatches by
  `load_role_templates_from_upvh`, plus vanilla fleet modes for roles `124`
  and `52`/`53`). All physical panel properties are derived host-free via
  `damage.tree` (PR #1110): `panel_box_from_points` (pure-X tilted OBBs for
  roles `4`/`5`/`8`, car-aligned AABBs otherwise), `panel_body_mass`
  (`max(5 kg, 20 kg/m³ * V)`), `panel_box_inertia` (exact solid-cuboid
  inertia), and confirmed-static `hinge_defaults`. For the generated
  compound root hull see [PDL](pdl.md) (#1137).
- **Direct geometry-driven topology:** Door counts (`2` vs `4`, plus van side
  doors) come from `host_select.forza_info` / `_carbin_doors_from_car`; door
  and wing boxes come from vertex-index shut-line components (`part_components_arrays`)
  of Forza's `body` mesh; mirrors (`40`/`41`) are mounted directly under their
  physical parent (`31`/`32` door, `33`/`34` wing, `4` bonnet, or `38` chassis)
  via `MOUNT_TOUCH`/`MOUNT_REACH` before flattening; open-top cars omit absent
  glass panels/markers; wheel cylinders use exact `00BD5200` bounds
  (`make_cylinder_pdl`) and exact solid-cylinder principal inertia
  (`Ix = m r²/2`, `Iy = Iz = m(3r² + w²)/12`); canonical `default_seed_lights`
  supply host-free seed lights before `generated_lights` replaces them.
- **Active markers only:** Emits only `Driver.exe` 1.04-read marker roles
  (`10`/`11` seats, `46` front coupling, `47` steering, `63`/`64`/`65`/`67`
  glass, `77` exhaust `<= 4`, `81` engine, `85` light-trail attachments).
- **Roster-wide offline validation (721 / 721 cached FH1+FM4 cars, 0 failures):**
  Every generated car (with PR #1110 panel physics + `default_seed_lights`)
  passes `upvh.parse`, `Tree.decode(data).encode(derive_flags=True) == data`,
  and `validate_invariants(..., strict_wheels=True, strict_modl=True)` (all
  runtime-meaningful `host_free.py` rules, wheel `hinge.pivot == wheel.hub == -body.pos`
  alignment, and zero-dead-part MODL UID / LOD-link / attachment checks):
  - Slots: max `24` (`<= 31`); panel-data models: max `27` (`<= 63`); records:
    `52..67` (with 17 canonical seed lights; `35..50` without lights, vs `77`
    on donor 266).
  - Pure-X tilted panel OBBs derived directly from Forza vertex clouds:
    `2,651` total (`1,317` glass role 8, `684` bonnet role 4, `650` boot role 5).
  - Body classes covered: 213 coupes, 112 hatches, 111 race, 99 supercars, 69
    sedans, 47 convertibles, 39 muscle, 18 SUVs, 7 pickups, 3 vans, 1 wagon, 1
    truck, 1 bus (`54` open-top, `347` split rear wheels; all `374` shared-wheel
    cars use `front_tyre` for rear wheel cylinder, inertia, and hub height).
  - Doors: `606` 2-door, `115` 4-door.
  - Headlights: `711` cars with symmetric `(50, 51)` pairs (including forward-split
    merged `glassLHL` on `CHE_Express2500Cargo_05`, `BUS_TOUR_12`, `DOD_Durango_99`),
    `10` FH1 traffic/utility cars with none (origin-dummy placeholders rejected).
  - Direct mirror mounts (`1,335` exterior wing mirrors; 3 centreline interior/cowl
    mirrors spanning `x = 0` rejected): `280` (+x door `31`), `264` (-x door `32`),
    `751` chassis (`38`), `38` bonnet (`4`), `2` front wings (`33`/`34`).
- **Generator checks.** These runs isolated `--host-free-hierarchy` on the
  then-default legacy path. The current command-line default includes
  hierarchy generation. To isolate it use `--legacy-host --host-free-hierarchy`.
  - `install_host_free_hierarchy` replaces the cloned donor's UPVH and
    full/interior/exterior MODL skeletons (carrying donor part-0 and needle-part
    LODs temporarily for pre-rebuild readers), preserves donor `host_hub_y` so
    staggered-tyre ground height matches the host VO3D, remaps donor `s9[0:2]`
    by role, and spatially seeds any generated panel role absent from the donor
    (e.g. role `124` active aero or 4-door rear doors on 2-door donors) so
    `DamagePlan` reads crush `s12` and decal `UV1` cleanly on every panel.
  - `finalize_host_free_upvh` restores direct Forza-space poses on panel hinges,
    root hull PDL (`opts.hull`), and role-46 coupling marker after
    `DamagePlan.patch_upvh` (preventing `hb.to(fb)` double-transforms while
    keeping `independent` aero/pop-up pivots and FH4 door hinges intact).
  - **8-archetype offline + `render_compare diff` verification:**
    `NIS_370Z_10` (2-door coupe), `BMW_M5_12` (4-door sedan), `MER_300SLR_55`
    (open-top roadster), `CHE_Express2500Cargo_05` (cargo van w/ side doors &
    merged `glassLHL`), `VW_GolfR_10` (hatchback), `FER_512TR_91` (FM4
    mesh-swap pop-up headlamps), `MAZ_Miata_94` (FH1 animated pop-up
    headlamps), and `MCL_MP412C_11` (FH1 4-piece active-aero wing) all build
    cleanly (`8/8 ok`, `0` fallbacks, `0` `upvh lint` problems, `0/0/0` dead
    MODL parts, `0` unread markers, `generated_lights=True` on all 8) and
    `render_compare diff` (`out/rc/host-free-hierarchy-v2`) reports **`0 drawn
    differently, 8 alike`** (`0.000` score delta across all 8 cars and views).
  - **24-car single-host `266` pipeline smoke test:** Running
    `install_host_free_hierarchy` -> `DamagePlan(hull=True)` -> `plan_mirrors`
    -> `LampPlan` -> `generated_lights.assign` -> `patch_upvh` ->
    `finalize_host_free_upvh` -> `generated_lights.rebuild` against single
    template `266` Desanne across 24 diverse FH1+FM4 cars (all 8 archetypes
    plus `BUG_VeyronSS_11`, `LEX_LFA_10`, `POR_997Turbo_07`, `MAZ_RX7_97`,
    `BUS_TOUR_12`, `KEN_T440_12`, `DOD_Durango_99`, `AUD_A4Avant_04`,
    `MAZ_MX5SL_10`, `FER_F40_87`, `TES_RoadsterS_11`, `SHE_Cobra427_65`,
    `AUD_RS3_11`, `AUD_2_R15TDI_09`, `LOT_Eleven_56`, `HUM_H1Alpha_06`)
    succeeded on **24 / 24** (`0` failures, `24 / 24` generated lights, `0`
    fallbacks, `40..66` records).
  - **Paired headless VM verification (confirmed-runtime):**
    - Initial 2-car PoC: `vm1-20261225-174811` vs `vm1-20261225-175010`
      (`NIS_370Z_10` + `BMW_M5_12`, host `266`).
    - End-to-end 5-archetype paired run: `vm1-20261225-213755` (`default`) vs
      `vm1-20261225-214135` (`--host-free-hierarchy`, `-ProbeIds '2,3,4,6,8'`
      covering `BMW_M5_12`, `MER_300SLR_55`, `CHE_Express2500Cargo_05`,
      `FER_512TR_91`, `MCL_MP412C_11`, `-Damage -DamagePanels -DamageSide
      -Views 'nose+lit,rear+lit' -DriveSeconds 3`): both runs `stage=finished
      crashed=False`, `0.0 mm` cockpit eye Y delta, `<= 1.0 mm` rest height
      delta, working side impacts, `fullVisualDamage`, `forceOpenPanels`,
      `removeAllPanels`, lit lamps / raised pop-ups, active-aero supercar, and
      cockpit driving (`60` speed samples, up to `78.3 mph`).

### Host-free `HostField` alignment and shut-line panel selection (`Part of #966`, confirmed-static)

Three coordinate-frame and panel-selection bugs in host-free damage assignment
were fixed with zero new fitted thresholds (`damage/plan.py`,
`damage/plan_fields.py`, `damage/hierarchy_gen.py`):

1. **`HostField` normalisation frame and synthetic-box suppression (`plan.py`, `plan_fields.py`):**
   `DamagePlan` previously initialised `_build_host_free_field()` before
   computing `self.forza_box`, so `HostField.tris` normalised against the
   mirror-free `layout.body_box` while `_votes_arrays` queried in `forza_box`
   (which includes exterior mirrors, widening X by up to `16.8%` on
   `FER_F142_10` and `14.0%` on `ACU_IntegraR_01`). Computing `forza_box`
   first and passing `norm_box=self.forza_box` yields `0.0` self-distance on
   every car's own body triangles. `_panel_norm_tris()` now propagates true
   per-triangle `layout.panel_tris_paint` flags into `HostField.tris` and
   skips synthetic 12-triangle AABB faces for all `SWINGS` roles (`31`/`32`,
   `33`/`34`, `52`/`53`, `54`/`55`) when `38` (`chassis`) already holds real
   `panel_tris`, preventing unfound synthetic door boxes from capturing
   `< 0.05 m^2` brakes/suspension (`MEY_Manx_71`) or stealing votes from
   adjacent front fenders (`LOT_2Eleven_09`).
2. **Front-wing exterior-geometry validation and area ranking (`hierarchy_gen.py`):**
   `_body_shutline_components` tracks per-triangle `is_paint`, `paint_area`,
   proved FH4 `fh4_glass.DoorSection` roles (`31`/`32`), and Xbox internal
   structural shader techniques (`black`, `frame`, `bottom`, `bottom_2`,
   `undercarriage`, `engine`, `cage`, `bumper_frame` from `forza_materials.py`).
   Front wings (`33`/`34`) use the physical wheel-arch rear bound
   `min(front_z - 0.22 * wb, front_z - front_rad)` and filter invalid geometry
   in `_valid_wing_component()` before ranking surviving exterior fenders by
   `(area, paint_area)` (so a tiny painted speck never beats a large bare-carbon
   fender like `fh1/BUG_VeyronSS_11`):
   - area-weighted mean normal in the exterior outward/upward half-space
     `(side_sign, +1, 0) > 0` (rejects inward walls, downward undertrays, and
     painted suspension springs/wishbones such as `CAN_Maverick_18`);
   - for unpainted candidates (`paint_area <= 0`), rejects exclusively internal
     Xbox structural techniques, under-hood liners/clamshell arches tucked
     under `panels[4]` (`hood`) within `MOUNT_TOUCH` (`0.02 m`, rejecting
     `BMW_M3E92_08` `hoodliner_a`, `DOD_ViperGTSACR_99`, `JAG_Etype_61`,
     `TRI_Spitfire_62`), and concave wheel-well liners facing the front wheel
     hub (`n · (centroid - hub) <= 0`).
3. **Proved FH4 doors, single-door preservation, non-overlapping zones, and axle bounds (`hierarchy_gen.py`, `plan.py`):**
   `_detect_doors_and_wings` claims proved FH4 `DoorSection` bones directly
   for `31`/`32` (preserving cab-over vans/trucks, `bmw_isetta_62`, and
   `DON_D8GTO_13`), and `DamagePlan.assignment()` keeps proved single-side FH4
   doors (`car.scene.door_bones`) in `self.swinging` when `self._host_free_mesh`
   so asymmetric 1-door cars (`bmw_isetta_62` front door `35,568` tris,
   `LOT_Eleven_56` single driver door `10,720` tris) are not suppressed by the
   missing opposite-side partner. For unproved doors, `_detect_doors_and_wings`
   partitions the front-door z-window before selecting doors
   (`z_hi = min(fd_z_hi + 0.15, fw_z_lo)`), enforces symmetric physical
   wheelbase bounds (`box.lo[2] >= rear_z` and `box.hi[2] <= front_z` for
   `31`/`32`; `box.lo[2] >= rear_z - rear_rad` and `box.hi[2] <= front_z` for
   `54`/`55`), and requires `paint_area > 0` whenever the car's `body` mesh
   carries painted skin.

- **1,480-car before/after survey (`33bfe4a5` vs patched, production FH4 path
  with `gamedb=None` matching `port_car.py:1715` and exact source-triangle
  material matching on baseline; `757` 4-wheel FH4 stock player cars + `2`
  6-wheel FH4 cars skipped + `721` Xbox FH1/FM4 cars = `1,478` valid, `0`
  errors, `0` invariant failures):**
  - `HostField.box` X mismatch (`> 0.1 mm`): **`1,217 -> 0` cars** (`609 -> 0`
    FH4, `608 -> 0` Xbox).
  - Unpainted concave wheel-well-liner front wings (`33`/`34`, `rdot <= 0`):
    **`995 -> 0` cars** (`377 -> 0` FH4, `618 -> 0` Xbox; `1,971 -> 0` sides).
  - Painted front wings (`33`/`34`): **`420 -> 1,252` cars** (`333 -> 639`
    FH4, `87 -> 613` Xbox; `823 -> 2,498` sides), plus `79` cars (`58` FH4,
    `21` Xbox; `154` sides) keeping genuine unpainted exterior fenders
    (`fh1/BUG_VeyronSS_11`, `ARI_Atom_13`, `CAT_R500_13`, `FOR_Coupe_32`,
    `FOR_13_MustangFD_15`, `BUG_VeyronSS_11`, `FOR_RangerT6_14`,
    `KTM_XBowGT4_18`, `LAM_Bellissima_17`, `PAG_ZondaR_10`/`HE`, etc.).
  - Doors extending behind rear axle: **`239 -> 1` cars** (`138 -> 1` FH4,
    `101 -> 0` Xbox; the sole remaining car is `fh4/DON_D8GTO_13`, whose
    proved `DoorSection` doors physically sit beside the rear axle).
  - Front doors extending past front axle: **`29 -> 8` cars** (`20 -> 8` FH4,
    `9 -> 0` Xbox; all `8` remaining are proved cab-over trucks/vans and
    `bmw_isetta_62`).
  - Swinging doors: `1,253 -> 1,455` cars (`548 -> 742` FH4, `705 -> 713`
    Xbox); swinging wings: `1,336 -> 1,196` cars (`644 -> 638` FH4,
    `692 -> 558` Xbox — dropping concave liners and clamshell under-hood arches
    while recovering painted and genuine unpainted exterior fenders).
  - Review spot checks (all-section finest-LOD swinging triangles):
    `fh1/BUG_VeyronSS_11` keeps swinging carbon wings (`478/478 -> 482/482`),
    `CAN_Maverick_18` drops painted coil-spring wings (`33`/`34 = 0/0`) while
    gaining swinging proved doors (`2,805/2,797`), `bmw_isetta_62` keeps its
    single proved front door (`35,568/0`), `LOT_Eleven_56` keeps its single
    proved driver door (`0/10,720`), `MEY_Manx_71` drops all brake/suspension
    doors (`31`/`32 = 0/0`), `LOT_2Eleven_09` keeps swinging painted wings
    (`1,091/1,091`, `31`/`32 = 0/0`), `ARI_Atom_13` keeps swinging unpainted
    wings (`2,701/2,701`, `31`/`32 = 0/0`), `CAT_R500_13` keeps all
    `5,610/5,612` swinging wings (`31`/`32 = 0/0`), `TG_TrackTor_18` keeps
    painted fenders on `33`/`34` (`1,190/1,221`), and `DOD_ViperGTSACR_99` /
    `JAG_Etype_61` / `TRI_Spitfire_62` drop under-hood clamshell arches
    (`33`/`34 = 0/0`).
  - `fh4/ACU_IntegraR_01`: front fenders unify into swinging `33`/`34`
    (`598/659 -> 1,894/1,895` finest-LOD tris), recovering all **`82` LOD 1**
    (`838/838 = 100%` owned), **`17` LOD 2**, and **`28` LOD 3/4** (`+127`
    total) `fh4_backing` wheel-arch triangles (`+122` opaque gap pixels /
    `3,188` changed arch pixels in exterior front-3/4 render). The remaining
    `26` unowned tris each at LOD 3/4 belong to multi-component seam-split
    fenders (deferred to PR 2).
- **Paired host-free builds (`10/10` `0 problem(s)` archive lint) & legacy-host
  control:** `LOT_2Eleven_09`, `ARI_Atom_13`, `CAT_R500_13`, `ACU_IntegraR_01`
  (FH4) and `DOD_ChargerSRT8_06@fm4` (FM4 control; `render_compare diff`
  `0.682 -> 0.682`, `0 drawn differently, 1 alike`), plus byte-identical
  `--legacy-host` verification on `DOD_ChargerSRT8_06@fm4` against `33bfe4a5`.

### Host-free door-pair alignment and front-cabin anchoring (#1354, confirmed-static)

*December 2026, confirmed-static across 1,478 cars (`721` Xbox FH1/FM4 + `757`
FH4 4-wheel stock cars).*

Three structural gaps in `hierarchy_gen.py` caused unproved left/right front
doors (`31`/`32`), rear doors (`54`/`55`), or van side cargo doors (`52`/`53`)
to select opposite ends of the vehicle, horizontal sills/roofs, or non-door
upper cargo panels:

1. **Independent per-side area ranking in `_assign_side_pair`:** Each side
   (`+x` and `-x`) independently chose its single largest `(paint_area, area)`
   component inside `z_window`. When one side's front door was split into two
   shut-line sub-components (e.g. `fm4/CIT_DS4_11`: right front `0.3782 + 0.0732`
   m² vs right rear `0.4296` m²; `fh1/EAE_Speedster_12`: right door vs low sill;
   `fm4/AUD_2_R10_08`; `fm4/LOT_Eleven_56`; `fm4/MER_300SLR_55`) or faced an
   asymmetric cargo wall (`fh1/CHE_Express2500Cargo_05`: left upper window
   recess `0.7541` m² vs left front cab door `0.4367` m²), the two sides
   selected longitudinally disjoint panels.
2. **Horizontal low sills/undertrays outranking side doors:** Ranking solely by
   3D surface area allowed folded horizontal sills/rockers below the steering
   wheel (`fm4/DOD_2_ViperCC_08`: sills `0.5501` m² 3D paint with only `0.2171`
   m² outward YZ vs `0.3592` m² horizontal XZ and `y_hi = +0.05 < steer_y =
   +0.49`, beating the `0.4738` m² left door with `0.4439` m² outward YZ;
   `fm4/DOD_11_ViperCC_08`; `fm4/DOD_ViperCC_03`; `fh1/AST_DBR1_58`;
   `fm4/FER_330P4_67`) to beat genuine vertical side doors.
3. **Missing front-cabin anchor and van Z/Y bounds in
   `_detect_doors_and_wings`:** Front doors previously used the 2-door
   rear-reaching lower bound `rear_z + 0.15 * wb` even on vans
   (`has_side_doors=True`), and never checked that unproved front doors overlap
   the car's own front occupant cabin span `cabin_z = [drv_seat.z, steer_piv.z]`
   (already derived from Forza's steering wheel and driver seat markers). Across
   all 721 Xbox cars, `704/721` already overlapped `cabin_z`, and all `17/17`
   misses were genuine non-door mis-selections (DS4 rear door,
   Express/Transit/Vandura cargo walls, AH_3000/MGA/300SLR/Eleven front
   cowls/louvers, SX4/F1GT/Speed8 rear intakes, TransAm rear arch trim,
   `BUS_TOUR_12` under-floor luggage bays, two NASCAR roof trims). On
   cab-forward vans (`GMC_Vandura_83`) and semi trucks (`KEN_T440_12`),
   `cabin_z[1]` lies ahead of `fw_z_lo`, so extending
   `fd_w_hi = max(min(fd_z_hi + 0.15, fw_z_lo), cabin_z[1])` recovers their true
   cab doors without relaxing `box.hi[2] <= front_z`. Meanwhile, van side cargo
   doors (`52`/`53`) had no vertical or longitudinal bound against the front
   doors (`31`/`32`), allowing upper blind-window indentations (`y = [+0.57,
   +1.16]` on `CHE_Express2500Cargo_05`, strictly above `31`/`32`'s `y = [-0.25,
   +0.20]`) to be claimed as swinging `52`/`53` and leak across the B-pillar
   into coarse-LOD cab triangles (`LOD 4`/`5`).

- **Derived geometric rules (zero fitted thresholds, zero per-car exceptions):**
  - **Low-sill rejection (`_BodyComponent.is_side_facing` + `steer_y`):** For
    door candidates (`31`/`32`, `54`/`55`, `52`/`53`), reject horizontal-dominated
    components (`yz_out <= xz_abs`, the exact 45° side-vs-horizontal boundary)
    that sit strictly below the steering wheel (`box.hi[1] < steer_y`),
    eliminating horizontal sills/rockers and undertrays (`DOD_2_ViperCC_08`,
    `DOD_ViperCC_03`, `DOD_11_ViperCC_08`, `AST_DBR1_58`, `FER_330P4_67`) while
    preserving both curved canopy/gullwing doors wrapping at or above
    steering-wheel height (`MAZ_55_787B_91`, `MAZ_Furai_08`, `GUM_ApolloS_10`,
    `JOS_JT1_10`) and vertical lower door skins (`yz_out > xz_abs`: `CIT_DS4_11`,
    `CHE_Express2500Cargo_05`, `FOR_TransitSSV_11`, `GMC_Vandura_83`).
  - **Front-cabin anchor:** `detect_layout` computes `_detect_steering` and
    `seat_for_marker` before `_detect_doors_and_wings` and passes
    `cabin_z = (min(drv_seat.z, steer.z), max(drv_seat.z, steer.z))` and
    `steer_y = steer.y`. Unproved front doors (`31`/`32`) use
    `fd_z_lo = mid_z - 0.10 * wb` whenever `doors == 4 or has_side_doors`, must
    overlap `cabin_z`, and use `align_pair=True`. Rear doors (`54`/`55`) also
    use `align_pair=True`.
  - **Van side cargo doors (`52`/`53`):** Keep `align_pair=False` (preserving
    genuinely asymmetric vans such as `CHE_Express2500Cargo_05`, which has a
    solid doorless left wall and hinged right cargo doors), and when real front
    doors (`31`/`32`) exist, require `52`/`53` candidates to overlap the front
    doors' vertical span `Y` and terminate at or behind the front doors' rear
    edge (`box.hi[2] <= min(fd.lo[2]) + MOUNT_TOUCH`).
  - **Joint pair / partner alignment (`_assign_side_pair(..., align_pair=True)`):**
    Proved FH4 `DoorSection` bones are always claimed verbatim first; if one
    side is proved and the other is unproved, `_pick_aligned_partner` picks the
    best unproved candidate overlapping the proved box in both `Z` and `Y`
    (`_z_iou_if_y_overlap > 0`, suppressing disjoint louvers on single-door cars
    such as `MER_300slr_55`, `FER_500TR_54`, and `PEE_P50_62`); if neither side
    is proved, `_pick_aligned_pair` jointly selects `(left, right)` maximizing
    `z_iou * (score_l + score_r)` over vertically overlapping (`y_overlap > 0`)
    pairs, preserving genuinely asymmetric doors that share the front shut line
    (`HYU_Veloster_12`, `HYU_VelosterRMR_11`). Whenever a proved FH4 door
    (`role in proved_boxes`) or an Xbox single-sided door (`car.scene is None`,
    where Forza has no `DoorSection` bones) has no aligned opposite partner,
    the absent partner is omitted (`fallback=None`) rather than fabricating a
    synthetic box: a phantom partner record in UPVH causes
    `DamagePlan._partner()` to suppress the real door from `self.swinging`
    (`fm4/MER_300SLR_55`), whereas omitting it keeps the real single door
    swinging and eliminates phantom opposite-door glass splits
    (`fh4/PEE_P50_62` `glassRF:window`). Conversely, on FH4 cars with zero
    proved door bones (`car.scene is not None` and `not proved_boxes`), an
    unproved one-sided shut-line hit is an asymmetric welded body seam on a
    doorless vehicle (`fh4/RJ_37_Pro2Truck_16`, `fh4/JEE_WillysMB_45`,
    `fh4/PEE_Trident_65`), so the fallback partner is kept and no bogus
    single-sided door swings.
- **Why `CIT_DS4_11` stays `doors=2` in `hierarchy_gen.py`:**
  `host_select.door_count()` previously returned `None` on 5-door hatchbacks
  with vertical hidden C-pillar rear door handles (`CIT_DS4_11`, `CHE_Spark_11`,
  `SEA_LeonCupraR_10`); detecting C-pillar rear handles was filed in #1363 and
  landed on `master` in #1371 (`0682da8c`), giving `CIT_DS4_11` `doors=4`
  (`31`/`32` front + `54`/`55` rear). `hierarchy_gen.py` stays handle-agnostic
  and guarantees aligned `31`/`32` in both `doors=2` and `doors=4` modes.
- **1,478-car before/after audit (`721` Xbox + `757` FH4, `0` errors) and
  `DamagePlan.assignment()` verification across all changed cars:**
  - **Xbox (`721` cars):** `29` changed (`28` post-#1371), `692` unchanged.
    Front-door Z mismatches (`|dcz| > 0.05 m` or `z_iou < 0.85`): **`9 -> 2`**
    (sole remaining pair: genuinely asymmetric 3-door `HYU_Veloster_12` and
    `HYU_VelosterRMR_11`, `z_iou = 0.81`). Rear-door mismatches: **`0 -> 0`**.
    Zero real doors suppressed to chassis across all 29 changed cars.
    - `fm4/CIT_DS4_11`: `31` & `32` both `[-0.021, +1.032]` (was `32` on right
      rear `[-0.918, -0.007]` under `doors=2`; post-#1371 `0682da8c`, builds as
      4-door with `31`/`32` front and `54`/`55` rear).
    - `fh1/CHE_Express2500Cargo_05`: `31` moves from left upper blind window
      `[-0.950, +0.311]` to left front cab door `[+0.417, +1.459]` (matching
      `32` `[+0.418, +1.459]`); `52` drops the doorless left wall (`None`),
      `53` claims the lower right cargo door `[-0.398, +0.409]`; LOD1 `glassLF`
      moves from `38` to `31`; `0` cargo triangles leak into the front cab at
      any LOD (`1..5`); mirrors remain under chassis `38` in packed UPVH.
    - `fh1/BUS_TOUR_12`: cab-over (`cabin_z = [+6.05, +6.48] > front_z = +4.27`)
      drops mismatched under-floor luggage bays from `31`/`32` (`real=False`,
      suppressed by `plan_fields`), removing stray luggage-bay tris on
      `glassLM`/`glassRM`.
    - `fm4/DOD_2_ViperCC_08` (plus `DOD_11_ViperCC_08`, `DOD_ViperCC_03`):
      low horizontal sills (`out_yz = 0.217 < abs_xz = 0.359`, `y_hi = +0.05 <
      steer_y = +0.49`) are rejected so both `31` and `32` select the real
      vertical doors (`y = [+0.04, +0.61]`, `z = [-0.76, +0.44]`, preserving
      right mirror `41` on door `32`).
    - `fm4/MER_300SLR_55`: rejects the forward right louver (`[-0.015, +0.561]`)
      and omits the absent right door `32` (`panels` has `31` only), keeping the
      single real left door `31` swinging (`self.swinging = [31]`).
    - `fm4/LOT_Eleven_56`: aligns right door `32` off the front footwell panel
      (`[-0.128, +0.439]`) onto the true driver cockpit door (`[-0.674, -0.129]`,
      matching `fh4/LOT_Eleven_56`'s authored `boneDoorRF` `[-0.6887, -0.1224]`).
      With `32` in its true position, `lexanRM`'s `chrome_2` bezel (`26` tris,
      `9` with `|nx| = 0.053..0.493 < 0.5`) hits the pre-existing `plan.py` /
      `side_glass.py` non-glass trim split (74 split non-glass trim subsections
      already present inside `_SIDE_SECTIONS` on `origin/master`, filed in
      #1379).
    - Sloped canopy/gullwing controls (`MAZ_55_787B_91`, `MAZ_Furai_08`,
      `GUM_ApolloS_10`, `JOS_JT1_10`): unchanged from baseline (their real
      doors wrap above `steer_y` and stay selected).
    - Other Xbox recoveries (`21` cars): `FOR_TransitSSV_11` & `GMC_Vandura_83`
      (front cab doors + lower side cargo doors with zero cab leak),
      `KEN_T440_12`, `EAE_Speedster_12`, `AST_DBR1_58`, `FER_330P4_67`,
      `AUD_2_R10_08`, `AUD_3_R18TDI_11`, `AH_3000_65`, `MG_MGA_58`,
      `MCL_F1GT_97`, `MCL_41_McLarenF1GTR_98`, `MCL_43_McLarenF1GTR_97`,
      `BEN_7_Speed8_03`, `SUZ_1_SX4_11`, `PON_TransAm_73`,
      `CHE_2_MonteCarloSS_11`, `FOR_1_Fusion_11`, `FOR_FocusZX4_05` (`55`),
      `POR_16_RSSpyder_08`, `POR_7_RSSpyder_08`.
  - **FH4 (`757` 4-wheel stock cars, `2` 6-wheel skipped):** `23` changed +
    `1` single-proved panel-omission cleanup (`bmw_isetta_62`), all `0`-bone,
    `1`-bone, unproved `54`/`55` rear doors, or `52`/`53` van side doors
    (**`0` proved 2-door FH4 front doors changed**; `RJ_37_Pro2Truck_16` and
    `PEE_Trident_65` remain unchanged from `origin/master` with `0` swinging
    front doors). Front-door Z mismatches: **`11 -> 4`**
    (`HYU_VelosterN_19` plus unchanged 1-bone `JAG_CType_53`, `JAG_DType_56`,
    `JAG_Etype_61`; `PEE_P50_62`, `MER_300slr_55`, and `FER_500TR_54` drop
    their phantom opposite door records, eliminating `PEE_P50_62`'s
    `glassRF:window` split across LODs 1–3). Rear-door Z mismatches:
    **`2 -> 0`** (`VW_Baja_70` and `pol_rzr1000_15` — both 2-seat buggies
    classified as `suv`/`doors=4` in FH4 — align their unproved `54`/`55` side
    panels). Zero new splits across all changed FH4 cars.

### Proved FH4 rear-door claiming in `hierarchy_gen.py` (#1375 Part 2, confirmed-static)

*December 2026, confirmed-static across 1,481 cars (`722` Xbox FH1/FM4 + `759`
FH4 stock player cars).*

PR `#1383` (`69ccdc45`) extended `fh4_doors.door_origin`, `swinging_doors`,
and `door_hinges` to `ALL_DOOR_ROLES` (`31`, `32`, `54`, `55`), fixing
`102/103` proved 4-door host-free FH4 cars while deferring `hierarchy_gen.py`.
Because `_collect_body_mesh` still mapped only front `fh4_doors.DOOR_ROLES`
and `_detect_doors_and_wings` ran `(54, 55)` without `claim_proved=True`:

1. `for_superdeluxewoody_46` (whose wood-panel rear doors have only `0.111 m²`
   painted window frame, below `PART_MIN_AREA = 0.15 m²`) fell back to the
   lower running-board strip (`z = [-0.862, +0.722]`) for `54`/`55`, keeping
   both rear doors held shut despite proved `boneDoorLR`/`boneDoorRR` meshes
   and pure-1-DOF GR2 tracks.
2. `101 / 103` proved 4-door host-free FH4 cars built initial `CarLayout`
   rear-door boxes (`panels[54]`/`[55]`) and `HostField` (`panel_tris[54]`/`[55]`)
   from geometry-only picks (often full-length `doorSill` or roof panels up to
   `1.777 m` off on `CAD_XTSLimo_13`, `1.154 m` on `JAG_IPACE_18`, `1.126 m`
   on `VW_TouaregR50_08`, and `1.017 m` on `BMW_M5E28_88`), leaving stray
   sill/roof triangles out of `chassis` (`38`) in `HostField`.

Switching `_collect_body_mesh` to `fh4_doors.ALL_DOOR_ROLES` and enabling
`claim_proved=True` on `(54, 55)` in `_detect_doors_and_wings` (mirroring
`31`/`32` with zero fitted constants and zero per-car exceptions), while
filtering unclaimed `< 0.05 m²` proved-door components out of `rem`
(`chassis_pts`) and `has_body_paint` when `doors < 4`:

- **1,481-car before (`69ccdc45`) vs after audit (`0` errors, `0` invariant
  failures):**
  - **Xbox (`722` cars: `170` FH1 + `552` FM4):** **`0` diffs** (byte-identical
    UPVH, `panel_tris`, and `panel_tris_paint`).
  - **FH4 (`759` stock cars: `757` host-free + `2` legacy 6x6):**
    - Exactly **`103 / 103`** proved 4-door host-free cars update (`0` mixed
      door components; `0` non-4-door cars changed across all `8` `doors == 2`
      cars with rear bones including `FOR_Transit_65`, `MIN_Traveller_65`,
      `HYU_VelosterN_19`, `AUD_RS7_13`, `HOT_2JetZ_18`, `VW_DoubleCab_61`,
      `VW_Type2_63`, `VW_Type2_HE_63`; `0` unproved 4-door cars changed; `0`
      front-door/wing/side-door/mirror-parent changes; `0` door-tear increases;
      `0` rear-bone misses and `0` foreign rear-door tris across all `103` cars
      and LODs `1–5`).
    - **`swinging_roles`:** `for_superdeluxewoody_46` moves from
      `[31, 32, 33, 34]` to `[31, 32, 33, 34, 54, 55]` (`part m²`: `0.111 ->
      1.688 m²` per side; `103 / 103` proved 4-door host-free FH4 cars now
      swing rear doors).
    - **Initial `CarLayout` rear-door boxes (`54`/`55`):** updated on `101 /
      103` proved 4-door cars (`CAD_XTSLimo_13` `1.777 m`,
      `for_superdeluxewoody_46` `1.227 m`, `KIA_Stinger_18` `1.164 m`,
      `DOD_Durango_18` `1.158 m`, `JAG_IPACE_18` `1.154 m`, `LAM_Urus_19`
      `1.153 m`, `VW_TouaregR50_08` `1.126 m`, `BMW_M5E28_88` `1.017 m`).
    - **Secondary `HostField` cleanup (`13` peers with LOD assignment diffs):**
      returning mis-picked sills/roofs to `chassis` (`38`) removes stray
      sill/roof leaks from front wings `33`/`34` and front structure `37`
      (`BMW_M5E28_88`, `BMW_M5E28_HE_88`, `DOD_Durango_18`, `JAG_IPACE_18`,
      `LAM_LM002_86`, `MIN_Countryman_18`, `POR_Cayenne_18`, `REN_MeganeRS_18`,
      `SUB_199_WRXSTIVT15r_16`, `SUB_199_WRXSTIVT15rWP_16`, `VW_TouaregR50_08`)
      and restores `304` upper-front-door trim tris to `31` on `LAN_Delta_92`.
      On `HOL_CommodoreVK_85` (L1 unchanged at `33: 2,747 / 34: 2,377`),
      removing rear-door tris from `38` exposes two `0.427 m²` root-owned L2–L4
      inner door-backing quads (`sub 32`) that hijack `part_spans` for
      `33`/`34` at coarse LODs (pre-existing `parts.py`/`plan.py` coarse-LOD
      span behaviour outside `hierarchy_gen.py`).
- **Paired `--host-free` builds (`69ccdc45` vs after on `ocean`, `/tmp/fix1375_p2`):**
  All `12` `.dsfcar` packages pass `dsfcar.validate` (`0` errors) and `0`
  mixed-pair triangles across masks `2, 4, 8, 16, 64`. Both controls
  (`NIS_370Z_10`, `BMW_M5E39_03`) plus `AUS_FX4_64` have byte-identical
  `.chnk` and `car.sp` payloads. `for_superdeluxewoody_46` gains `36,440`
  visible side px per rear door (`0 -> 36,440`), `6,354` exterior L1 tris per
  side, `38` inward rear-window tris per side, non-empty detached parts
  (`185,189 / 117,117 / 23,23` at masks `4/8/16`), exact 3D B-pillar hinges
  (`(0.7966, 0.0895, -0.2656)` / `(-0.7993, 0.0386, -0.2648)` vs bogus sill
  pivot at `z = +0.7223`), and `+0.210 m` outward swing at `+30°`.
  `JAG_IPACE_18` (`+0.292 m`), `VW_TouaregR50_08` (`+0.327 m`), and
  `AUS_FX4_64` (`+0.215 m`) all rotate cleanly outward with non-empty detached
  parts. No in-game test.

### Host-free asymmetric 3-door single rear side doors (`Part of #937`, confirmed-static)

*December 2026, confirmed-static across 1,480 cars (`721` cached Xbox FH1/FM4 +
`759` FH4 stock player cars) and all `150` vanilla DSF vehicles.*

1. **Vanilla UPVH evidence:** Vanilla `dngvehicles.sp` natively ships single
   rear side doors without an opposite partner: spool `199` (`Pick Up 03`,
   `[31, 32, 55]`), spool `288` (`Pick Up 08`, `[31, 32, 55]`), and spool `208`
   (`SUV 07`, `[31, 32, 54]`). `DamagePlan._partner()`, `upvh.lint`,
   `hierarchy_gen.validate_invariants`, `fh4_doors.swinging_doors`,
   `fh4_doors.active_door_hinge`, and `finalize_host_free_upvh` all support a
   single rear role (`55` without `54`, or `54` without `55`) with zero phantom
   opposite-side records.
2. **759-car FH4 census (`3b229ba7`):** After PR `#1396` (`3edd4ade`) gated
   `fh4_doors.door_bindings()` to proved side rear doors ahead of the rear axle
   (rejecting split cargo tailgates `MIN_Traveller_65`/`FOR_Transit_65` and
   centred canopy `HOT_2JetZ_18`), `110` FH4 cars prove at least one rear side
   door bone (`105` both `LR`+`RR` — `103` 4-wheel host-free + `2` legacy 6x6;
   `5` single rear bone `boneDoorRR`, `0` single `boneDoorLR`):
   - `HYU_VelosterN_19` (`[LF, RF, RR]`, `hinges={31, 32, 55}`, `doors=2`):
     asymmetric 3-door hatchback; `55` was omitted and inward `glassRR` (`58`
     tris) was stuck on `(0, 0)`.
   - `VW_DoubleCab_61` (`[LF, RF, RR]`, `hinges={55}`, `doors=2`; `LF`/`RF`
     exhibit `2.83`/`2.24 mm` origin translation `>= 1.0 mm` so front doors
     keep box hinges while `RR` has `0.00 mm` translation): asymmetric 3-door
     crew-cab pickup; `55` was omitted and inward `glassRR` (`87` tris) was
     stuck on `(0, 0)`.
   - `VW_Type2_63` and `VW_Type2_HE_63` (`[LF, RF, RR]`, `hinges={31, 32, 55}`,
     `body_class="van"`, `has_side_doors=True`, `doors=2`): emitted a partial
     unproved role `53` (`1,326` / `1,343` lower-skin tris on a horizontal
     `(0, 0, -1)` Z-axis hinge) instead of proved full `boneDoorRR` role `55`
     (`4,209` tris including upper window frame + inner door card on its exact
     FH4 3D rear-hinged suicide axis).
   - `AUD_RS7_13` (`[RF, RR]`, `hinges={32, 55}`): 4-door Sportback whose
     coarse LOD 2–5 `doorLF|doorRF` / `doorLR|doorRR` meshes bind to `root`
     (causing `door_bindings` to drop `boneDoorLF`/`boneDoorLR`, while
     production FH4 `gamedb=None` falls back to `coupe`/`doors=2`), dropping
     both rear doors and inward `glassRR` (`220` tris).
3. **Rule in `hierarchy_gen._detect_doors_and_wings` (zero fitted constants,
   zero per-car exceptions):** Collect `proved_rear_roles = {c.door_role for c
   in comps if c.door_role in (54, 55)}`, include `proved_rear_roles` in
   `claimed_door_roles`, run the `(54, 55)` `_assign_side_pair(...,
   claim_proved=True, align_pair=True)` pass whenever `doors >= 4 or
   proved_rear_roles` (with `fallback=None` when `doors < 4`), and skip the
   unproved van `52`/`53` fallback when `proved_rear_roles` is non-empty
   (`if has_side_doors and doors < 4 and not proved_rear_roles:`). Because
   `_assign_side_pair(..., align_pair=True)` only claims an unproved opposite
   partner that overlaps the proved rear door in Z and Y (`_pick_aligned_partner`,
   `fallback=None`), doorless left sides (`HYU_VelosterN_19`, `VW_DoubleCab_61`,
   `VW_Type2_63`, `VW_Type2_HE_63`) omit `54` completely while `AUD_RS7_13`'s
   real `+x` left rear door (`z_iou = 0.995`) is recovered cleanly alongside
   proved `55`.
4. **Full 1,480-car before (`3b229ba7`) vs after replay & 8-car paired builds:**
   - **Xbox (`721` cached FH1+FM4 cars):** **`0 / 721` diffs** (byte-identical
     UPVH SHA-256, `0` invariant errors).
   - **FH4 (`759` stock cars):** exactly **`5 / 759` changed**
     (`AUD_RS7_13`, `HYU_VelosterN_19`, `VW_DoubleCab_61`, `VW_Type2_63`,
     `VW_Type2_HE_63`), **`754 / 759` identical**, `0` UPVH invariant errors;
     host-free inward rear-door glass bindings reach `100%` of 4-wheel cars
     (`167/174 -> 170/174` sections on the production `gamedb=None` path, leaving
     only the `2` 6x6 legacy fallbacks `HEN_Velociraptor6x6_18` and
     `MER_G63AMG6x6_14`).
   - **Paired `--host-free` builds (`16` `.dsfcar` packages, `dsfcar.validate
     == []`, `0 problem(s)` lint):** all `3` controls (`AUS_FX4_64`,
     `FOR_Transit_65`, `MIN_Traveller_65`) have byte-identical `car.sp`. All `5`
     changed cars have **`0` opposite-side triangle leaks** across `kind 0`
     (`mask=4/8/16`, both `part 0` and detached parts), `kind 1` (`mask=64`),
     and `kind 2` (`mask=2`), with `55°` open-door glass-to-door separation
     dropping to **`0.0 mm`** (`HYU_VelosterN_19`: `666.6 -> 0.0 mm`, `58`
     inward `glassRR` tris on `(19, 22)`; `VW_DoubleCab_61`: `514.4 -> 0.0 mm`,
     `87` inward `glassRR` tris on `(16, 19)`; `AUD_RS7_13`: `818.6 -> 0.0 mm`,
     `220` inward `glassRR` tris on `(19, 22)`). `VW_Type2_63` /
     `VW_Type2_HE_63` move from partial role `53` (`1,326` / `1,343` tris,
     horizontal Z-axis) to full proved suicide role `55` (`4,209` tris each,
     exact FH4 3D vertical hinge). No in-game VM run.

### FH4 finest-LOD door proving & coarse-LOD bilateral side-splitting (`#1402`, `Part of #937`, confirmed-static)

*December 2026, confirmed-static across 1,480 cars (`759` FH4 stock player cars +
`721` cached Xbox FH1/FM4 cars) and `52` paired `--host-free` `.dsfcar` packages
(`104` total).*

1. **759-car FH4 census (`7a793844`):**
   - **Coarse-LOD `root`-bound `Doors` skins (`37` cars / `44` door sides: `36`
     `LF`, `7` `RF`, `1` `LR` on `AUD_RS7_13`, `0` `RR`):** On all `37` cars,
     `100%` of `Doors` draws at `finest = 1` (`LODS0`, Forza's articulated
     ForzaVista hero LOD) bind rigidly (`skinning_elements_count == 0`, single
     transform) to `boneDoor{LF,RF,LR,RR}` with rotating
     `Animations/door{side}_open.gr2` clips, while coarse driving LODs
     (`LOD 2–5`) collapse the door skins onto `bone=root` — either bilateral
     `doorLF_a_LOD*|doorRF_a_LOD*` / `doorLR_a_LOD*|doorRR_a_LOD*` (`29` cars,
     including `AUD_RS7_13`, `LAN_Delta_92`, `NIS_370Z_10`, `LAM_Huracan_15`,
     `LEX_LFA_10`, `SUB_WRXSTi_08/11`) or single-side `doorLF_a_LOD*` /
     `doorRF_a_LOD*` (`8` cars: `CHE_Chevelle396_67`, `FER_F12_13`,
     `FER_LaFerrari_13`, `FOR_Mustang_65`, `JEE_Trailcat_17`, `LAM_LP6704SV_10`,
     `SUB_WRXSTi_04`, `SUB_WRXSTi_05`). Across all `759` cars, `0` fixed/mixed
     `LODS0` doors pass, and `0` coarse-LOD `root`-bound door-skin triangles
     cross `x = 0`.
   - **Coarse-LOD bilateral `boneDoor*` meshes (`16` cars across all `4`
     bones):** Only `1` car (`bmw_isetta_62`) genuinely spans `x = 0` at
     `LODS0` (centred single front-opening nose door, no `boneDoorRF`). All
     other `15` cars are strictly single-sided at `LODS0` (`min(x * sign) > 0`)
     with `0` `x = 0`-crossing triangles at coarse LODs (`4` rear-door cars
     from `#1401` + `11` front-door cars: `BMW_Z4_19`, `CHE_HooniganNova_72`,
     `DON_D8GTO_13`, `FOR_14_FiestaGRC_17`, `FOR_DuallyHotRod_49`,
     `MIN_Convertible_18`, `NIS_777_240SXFD_97`, `QUA_Regalia_23`,
     `fer_488gtb_16`, `for_gt_05`, `for_superdeluxewoody_46`).
2. **Rules (`src/dsfforza/convert/fh4_doors.py`,
   `src/dsfforza/convert/damage/assignment.py` — zero fitted constants, zero
   per-car exceptions):**
   - `door_bindings()` evaluates `_rigid_bone_transforms` (and
     `_is_rear_side_door` for `LR`/`RR`) on `finest = min(lods)` (`LOD 1` /
     `LODS0`), proving all `44` previously dropped rigid door sides while
     keeping `LODS0` `root`-bound fixed doors (e.g. `SUB_WRXSTi_11` rear doors)
     and behind-axle/centred rear doors rejected.
   - `door_origin()` recovers strictly coarse-LOD (`not (mesh.levels_of_detail
     & 2)`, `kind == "Doors"`) `root`-bound door skins whose pipe-delimited
     tokens are exclusively `DOOR_PARTS` on one axle (`LF|RF` or `LR|RR`) with
     a proved bone in `bindings`, using that bone's `LODS0` bind transform so
     driving LODs (`mask=4/8/16`) retain their painted skins instead of losing
     them to chassis under two-way exclusion.
   - `split_door_side_tris()` + `is_side_split_door()` +
     `DamagePlan._assign_split_door_sub()` generalize `#1401`'s `x = 0`
     per-side split to both front (`31`/`32`) and rear (`54`/`55`) side doors
     in body, interior, and majority glass (routing unpaired front-door
     bilateral opposite halves such as `MCL_P1_13`'s `doorLF|doorRF` to
     swinging role `32` when active), while preserving centred `LODS0` nose
     doors (`bmw_isetta_62`) untouched.
   - Fail-closed guards from late `#1396` review: `_rear_axle_z()` guards
     malformed/empty `.carbin` (`TypeError`/`AttributeError`/`EOFError`) and
     missing `part_wheels`, and `_donor_rear_side_hinge()` /
     `active_door_hinge()` fail closed on synthetic UPVHs with zero wheels,
     negative/out-of-range hinge indices, or corrupt UPVH bytes.
3. **1,480-car replay & `52`-car paired `--host-free` builds (`7a793844` vs
   after):**
   - **Xbox (`721 / 721` cached FH1+FM4 cars):** **`0 / 721` diffs** (`0`
     invariant errors).
   - **FH4 (`759 / 759` stock cars):** **`48 / 759` changed** (`37`
     bone-restored + `11` coarse-bilateral front-door leak fixes), **`711 /
     759` identical**, `0` errors, `0` UPVH invariant failures, `0`
     `opp_body`/`opp_glass` leaks across all `758` non-Isetta cars.
   - **`AUD_RS7_13`:** proves all `4` bones (`[LF, RF, LR, RR]`), `doors` `2
     -> 4` (both `54` and `55` directly proved in `hierarchy_gen`, no unproved
     partner recovery needed), exact mirrored 3D hinges (`31`: `[+0.8887,
     0.0260, 0.9492]` matching `32`; `54`: `[+0.8965, 0.0618, -0.1469]`
     matching `55`), symmetric packed `kind 0` counts (`mask=4`: `31/32 =
     158/158`, `54/55 = 140/138`; `mask=8`: `30/30`, `33/33`; `mask=16`:
     `12/12`, `9/9`), full `kind 2` hero doors (`31`: `5,821 -> 11,864`, `54`:
     `3,891 -> 6,646`), and DriverEye `glassLR` (`220` tris) bound to `(28,
     24)` (`55°` separation `867.1 mm -> 0.0 mm`).
   - **Paired `--host-free` packages (`52` cars / `104` `.dsfcar`):** all
     `104` pass `dsfcar.validate == []` and `upvh lint` (`0 problem(s)`); all
     `4` controls (`HYU_VelosterN_19`, `VW_Type2_63`, `AUS_FX4_64`,
     `bmw_isetta_62`) have byte-identical `car.sp`; `0` mixed-pair tris, `0`
     opposite-side leaks (`part 0` and detached parts across masks `2, 4, 8,
     16, 64`), exact `part 0` vs detached-part parity, outward/upward `+30°`
     swing on every door, and `0.0 mm` `55°` glass-to-door separation. No
     in-game VM run.

### FH4 exact 3D GR2 hinges for Hood (`role 4`), Trunk (`role 5`), and multi-link exotic doors (`31`/`32`/`54`/`55`) (confirmed-static, confirmed-runtime)

*December 2026, confirmed-static across all `150` vanilla DSF vehicles and
`1,480` ports (`721` cached Xbox FH1/FM4 + `759` FH4 stock player cars);
confirmed-runtime on `ocean` (`-Damage -DamagePanels`) across `7` changed FH4
cars (`DOD_ViperGTSACR_99`, `for_gt_05`, `MER_SLSAMG_11`, `FOR_SVTRaptor_12`,
`JEE_Wrangler_12`, `ACU_RSXTypeS_02`, `KOE_Agera_11`).*

1. **Vanilla DSF hinge sign convention & UPVH fields (`out/vanilla/Install/dngvehicles.sp`,
   `Driver.exe` `0089AAE0`/`0089A8E0`/`0089BC80`/`008716E0`):**
   - Across all `150` vanilla vehicles (`140` role-4 bonnets: `111` rear `-X`,
     `29` front `+X`; `124` role-5 boots: `107` front `+X`, `15` rear/drop-down
     `-X`, `2` side-swinging `±Y`; plus `376` doors on roles `31`/`32`/`54`/`55`),
     positive right-handed rotation (`+θ`) around `hinge +0x10` (`axis`) is
     unconditionally the opening direction for every panel orientation.
   - `hinge +0x20/+0x24` `(limit, param)` share the same modal defaults across
     every vanilla orientation — `(0.5655, 24.0)` on role `4` (`103/111` `-X`,
     `20/29` `+X` bonnets) and `(0.5655, 15.0)` on role `5` (`100/107` `+X`,
     `10/15` `-X`, `2/2` `-Y` boots) — while doors (`31`/`32`/`54`/`55`) are
     `100%` invariant at `(0.0, 0.0)` (`376/376`).
   - Record `+0x10` bits `16..21` (`FLAG_HINGE_AXIS_MASK`) match
     `upvh.hinge_axis_bit(axis)` on `140 / 140` vanilla bonnets and `124 / 124`
     vanilla boots (`0` mismatches).
2. **Exact finite-screw 1-DOF hinge projection & bound-bone discovery
   (`src/dsfforza/convert/fh4_doors.py`, `hierarchy_gen.py`, `hierarchy_patch.py`,
   `fh4/export.py` — zero fitted constants, zero per-car exceptions):**
   - **Full ancestor composition & finite screw:** `_world_screw_hinge()`
     evaluates world-space pose `W_art(t) = W_parent_static @ prod(M_k(t))`
     across all animated ancestors from `t_0` to `t_1` (handling Koenigsegg's
     animated parent bones and McLaren/Mercedes/Lamborghini/Bugatti multi-link
     linkages), extracts the exact finite rotation `R_rel = R_1 @ R_0^T`,
     unit screw axis `omega = log(R_rel) / theta`, and exact 1-DOF screw axis
     point `p_screw = p_0 + 0.5 * r + (0.5 / tan(theta / 2)) * (omega × r)`
     (with `r = dp - (dp · omega) * omega`, reducing identically to `p_0` when
     `dp == 0`).
   - **Geometric validity gates (no fitted thresholds):**
     - Finite relative transform `delta = wt @ inv(w0)` (`np.all(np.isfinite(delta))`),
       rotation orthogonality `max |R^T R - I| < MAX_ORTHO_ERR` (`1e-2`),
       non-degenerate half-angle `sin(theta / 2) >= 1e-6`, and finite
       `p_screw` / `axis`.
     - `MIN_SCREW_SWING_DEG = 15.0`: sits in the empty roster-wide gap
       `[1.1°, 18.4°)` separating sliding/lift-off panels (`<= 1.1°`) from real
       rotating hoods (`>= 18.4°`), trunks (`>= 23.2°`), and doors (`>= 37.3°`).
     - For transverse X-axis lids (`|axis[0]| >= 0.99`), slides `p_screw`
       strictly along the rotation line `axis` onto `x = 0` (geometrically
       identical rotation; normalizes off-center artist bone origins such as
       `for_superdeluxewoody_46`'s `x = -1.767`).
   - **Finest-LOD strict-majority bound-bone resolution (`_scene_panel_bones`):**
     Reads modelbin mesh metadata at finest LOD (`LODS0`) without decoding
     vertex buffers, selecting the unique non-root rigid skin bone carrying
     `> 50%` of the panel's triangles:
     - Resolves swapped lids (`LAM_LP6704SV_10`: rear engine cover `Hood`
       bound to `boneTrunk`, front frunk `Trunk` bound to `boneHood`).
     - Resolves multi-link rear clamshells whose canonical `boneTrunk` rotates
       opposite to the skin (`AST_VantageGT12_16` `boneTrunkArm_002`,
       `KOE_Agera_11` `boneTrunkSpindle`, `KOE_AgeraRS_17`/`koe_one_15`
       `trunkSlaveTop`).
     - Resolves descendant door bones (`KOE_CC8_02`/`koe_regera_16`
       `boneDoorRatationLF/RF`, `KOE_CCX_06` `boneDoorLFHingeL/R`,
       `KOE_Jesko_20` `boneDoorPartL/R`, `MCL_P1_13`/`MCL_P1Owen_13`
       `boneStrutLowerRF`) and case-insensitive bone names (`MCL_MP412C_11`
       `bonedoorRF`, lowercase `bonehood`/`bonetrunk`).
     - Rejects twin-flap split bonnets (`ALF_P3_34`, `BEN_8Litre_31`,
       `BEN_Blower_31`, `MG_TA_38`, `MOR_AeroGT_19`, `MOR_AeroSS_10`,
       `QUA_Regalia*`) whose single DSF `hooda` combines both left and right
       halves (e.g. `MG_TA_38`: `6,676` root tris on right half + `4,443`
       moving tris on left half), and fixed-hood cowl flaps
       (`CHE_Chevelle_70`), preventing a 2-half bonnet from swinging one side
       into the engine bay. (`MER_SSK_29` returns `{4: 'boneHood',
       5: 'boneTrunk'}` and extracts a `172.52°` `+Z` hinge, but has no
       role-4 UPVH record.)
   - **Outward opening guard (`hinge_opens_outward`):** Enforces strictly
     outward/upward `+30°` panel motion against the panel's DSF AABB and
     rejects centerline-bisecting longitudinal lid axes via the threshold-free
     geometric test `abs(ax[2]) > max(abs(ax[0]), abs(ax[1])) and box.lo[0] <
     piv[0] < box.hi[0]`. Both `hierarchy_gen.py` and `hierarchy_patch.py`
     keep record `+0x10` bits `16..21` synchronized with
     `upvh.hinge_axis_bit(ax)`.
3. **Full 1,480-car BEFORE (`872a2f11`) vs AFTER offline replay (`0` errors,
   `0` UPVH invariant failures, `0` inward-swinging panels):**
   - **Xbox (`721 / 721` cached FH1+FM4 cars):** **`0 / 721` diffs**
     (byte-identical UPVH SHA-256).
   - **FH4 (`759 / 759` stock player cars):** `534 / 759` cars gain one or
     more exact GR2 hinges (`0` lost pure-hinge doors; `0` regressions `> 0.5 mm`
     or `> 0.1°` across all `1,484` pre-existing pure-hinge doors):
     - **Hood (`role 4`):** `0 -> 476` exact GR2 hinges applied (`477`
       extracted; `MER_SSK_29` has no role-4 UPVH record): **`95`**
       front-hinged (`+X`, flipped `180°`, up to `2,026.9 mm` pivot shift on
       `AST_Vulcan_HE_16`) and **`381`** rear-hinged (`-X`, same-direction
       pivot correction median `45.2 mm`, p90 `108.6 mm`, max `265.8 mm` on
       `AUD_TTS_15`).
     - **Trunk (`role 5`):** `0 -> 455` exact GR2 hinges applied (`459`
       extracted; `4` cars lack a role-5 UPVH record): **`406`** front-hinged
       (`+X`, same-direction pivot correction median `44.7 mm`, p90 `109.9 mm`,
       max `1,126.1 mm` on `LEX_LFA_10`, `816 mm` on `ACU_RSXTypeS_02`),
       **`43`** `-X` (`22` rear-hinged mid-engine clamshells/covers including
       `for_gt_05`, `FOR_GT40_64`, `PAG_ZondaCinque_09`, `PAG_Huayra_12`,
       `POR_996GT1_98`, `WM_LykanHyperSport_16`, `LAM_LP6704SV_10` frunk +
       `21` bottom-hinged drop-down pickup/SUV/cab tailgates including
       `FOR_SVTRaptor_12`, `FOR_RangerRaptor_19`, `JEE_Gladiator_20`,
       `MER_XClass_18`, `CHE_ColoradoZR2_17`, `AUS_FX4_64`), and **`6`**
       side-swinging (`+Y`) SUV/van tailgates (`JEE_Wrangler_12`,
       `JEE_Trailcat_17`, `LR_SeriesIII_72`, `LR_SeriesIII_HE_72`,
       `REL_SupervanIII_72`, `TOY_LandCruiserArctic_16`).
     - **Doors (`31`/`32`/`54`/`55`):** `1,484 -> 1,632` exact GR2 doors
       applied (`+148` newly unlocked across `73` cars: `47` exotic
       non-vertical doors across `26` cars including `MER_SLSAMG_11` /
       `POR_906_66` gullwings, `BUG_EB110SS_92` / `LAM_DiabloGTR_99` /
       `LAM_LP7504SV_16` / `LAM_Bellissima_17` scissors, all `7` Koenigsegg
       synchro-helix dihedrals, `MCL_MP412C_11` / `MCL_600LT_19` / `MCL_650S*`
       / `MCL_720Spider_19` / `MCL_P1*` butterflies, `JAG_CX75_10`,
       `QDA_VTech_77`; plus `101` multi-link conventional/swan-wing doors
       across `47` cars).
4. **Paired `--host-free` builds & live `-Remote ocean -Damage -DamagePanels`
   verification (confirmed-runtime):**
   - Built `8` paired cars (`16` `.dsfcar` packages: `DOD_ViperGTSACR_99`,
     `for_gt_05`, `MER_SLSAMG_11`, `FOR_SVTRaptor_12`, `JEE_Wrangler_12`,
     `ACU_RSXTypeS_02`, `KOE_Agera_11`, `AUS_FX4_64`); all `16` pass
     `dsfcar.validate == []` and `upvh lint == 0`.
   - Live `forceOpenPanels` runs on `ocean` (`crashed=False`, `0` errors):
     - `DOD_ViperGTSACR_99` (`311`, BEFORE `ocean-20261230-104448` `observe-67`
       vs AFTER `ocean-20261230-104431` `observe-85`): front-hinged clamshell
       hood opens cleanly from the front nose instead of backwards at the
       windshield.
     - `for_gt_05` (`312`, BEFORE `ocean-20261230-104448` `observe-120` vs
       AFTER `ocean-20261230-110115` `observe-37`): rear mid-engine clamshell
       hinges at the rear bumper (`-X`) and front hood hinges at the front nose
       (`+X`).
     - `MER_SLSAMG_11` (`313`, BEFORE `ocean-20261230-110127` `observe-39` vs
       AFTER `ocean-20261230-110115` `observe-82`): both gullwing doors lift
       cleanly upward from the roof hinge (`±Z`) with mirrors attached.
     - `FOR_SVTRaptor_12` (`314`, BEFORE `ocean-20261230-110127` `observe-76`
       vs AFTER `ocean-20261230-112020` `observe-27`): pickup tailgate hinges
       at the bottom edge (`-X`) and drops downward flat instead of pitching up
       from the top lip.
     - `JEE_Wrangler_12` (`315`, BEFORE `ocean-20261230-110155` `observe-54` vs
       AFTER `ocean-20261230-110140` `observe-41`): tailgate + spare wheel swing
       cleanly sideways to the right on the `+Y` vertical hinge.
     - `ACU_RSXTypeS_02` (`316`, BEFORE `ocean-20261230-110155` `observe-106`
       vs AFTER `ocean-20261230-110140` `observe-74`): hatchback lifts cleanly
       from the roofline (`-816 mm` pivot fix), eliminating cabin/glass clipping.
     - `KOE_Agera_11` (`317`, BEFORE `ocean-20261230-112115` `observe-13` vs
       AFTER `ocean-20261230-112104` `observe-22`): both synchro-helix dihedral
       doors lift cleanly upward instead of swinging conventionally sideways,
       and the rear clamshell (`boneTrunkSpindle`) lifts cleanly upward.

### FH4 bone- & attachment-driven accessory ownership, multi-component fenders, and `role 124` fixed rear wings (Car-Damage P0 #2B, confirmed-static, confirmed-runtime)

*December 2026, confirmed-static across `759` FH4 stock player cars (`757` 4-wheel
host-free + `2` legacy 6x6 skipped) and `5` Xbox control cars (`fh1/BUG_VeyronSS_11`,
`fh1/MCL_MP412C_11`, `fm4/ACU_RSXTypeS_02`, `fm4/CIT_DS4_11`,
`fm4/DOD_ChargerSRT8_06`); confirmed-runtime on `ocean` (`-Damage -DamagePanels`)
across `MER_SLSAMG_11` (`328`), `for_gt_05` (`329`), and `AUD_2_SportQuattro_86`
(`330`).*

1. **Unskinned `boneHood`/`boneTrunk` parent-walk, cross-`kind` lid bones, non-wing
   skinned lid draws, and coarse-LOD carry-forward (`fh4/lids.py`, `fh4/parts.py`,
   `damage/plan.py`):**
   - `_ancestor_lid()` walks `bone.parent_index` (with `_skeleton.gr2` ancestor
     fallback when a local modelbin omits an intermediate bone, excluding
     `fh4_aero.affected_bones`) for both unskinned (`skin == 0`) and skinned
     (`skin > 0`) draws across `_LID_EXTERIOR_KINDS` (`hood`, `trunk`, `fenders`,
     `platform`, `doors`, `sideskirts`, `primarylights`, `secondarylights`),
     preserving `_window_lid_bind`'s `_FIXED_WINDSCREEN_PARTS` guard and PR #1415's
     dedicated light panel routes.
   - Non-wing skinned draws uniquely descending from `boneHood`/`boneTrunk`
     (`HON_CRXMugen_84` `+3,651` hood tris, `PAG_ZondaR_10` `+2,572` hood tris,
     `LOT_Elise111S_05` `+384` trunk tris) bind cleanly; `RootLidTracker` carries
     unambiguous LOD 1 `(attachment_path, token, material, ext_name) -> lid_bind`
     forward to coarse LODs (`2..5`) where Forza collapses the bone to `root`
     (including coarse `FenderSection` draws such as `FOR_SVTRaptor_12`'s
     `fendersBadge` at LOD 2+, `176`+ cars).
   - Recovers `MER_SLSAMG_11`'s `1,922`-tri active spoiler `Trunk/wing_a.modelbin`
     (`role 5: 7,581 -> 9,503`), `FOR_SVTRaptor_12`'s `fendersBadge` on `boneHood`
     (`role 4: 12,535 -> 13,696`), `PAG_Huayra_12`'s front/rear flaps (`+1,652`
     hood / `+1,628` trunk), `ACU_RSXTypeS_02`'s rear wiper + struts (`+1,902`
     trunk), `BEN_ContinentalGTS_13` (`+1,272` trunk), `JAG_FTypeCoupe_15`
     (`+6,815` trunk), and `FOR_FiestaSTRX43_15` `wingCustomLivery` (`+251` trunk).
2. **`RootLidTracker` expansion (`fh4/lids.py`):**
   - Adds `"livery"`, `"custom"`, and `wiperbase*` to root lid-accessory tokens
     (strictly excluding `trunkbay`/`trunkframe`/`enginebay`/`storagerbay`),
     includes already-bound `LidSection` draws (e.g. `boneTrunk`-bound `glassR`)
     in the moving lid surface during Voronoi queries, and tests 2D paint-decal
     `<lid>livery` overlays against non-candidate exterior geometry so flush 3D
     `<lid>vent`/`<lid>trim` bezels intersecting the ~0.5 mm decal plane do not
     knock out genuine lid decals (`AUD_2_SportQuattro_86` `trunklivery` `+752`
     tris, `DOD_ViperSRT10ACR_08` `hoodlivery` `+417` tris,
     `MRC_CougarEliminator_70` `hoodlivery` `+1,146` tris, `VW_34_BeetleGRC_17`
     `hoodlivery` `+123` tris).
   - **Un-boned `Trunk/wing*` base-contact classification (`84` FH4 cars):**
     `_wing_touches_trunk()` uses `_lid_surface_ids("trunk", sections)` for the
     trunk surface (matching `_resolve_lid`, so already-promoted `LidSection`
     draws count with `trunk`, not against it) and excludes non-structural
     lamp/interior overlays (`interior`, `taillight*`, `headlight*`,
     `indicator*`, `primarylights*`) from competing surfaces so embedded CHMSLs
     inside rear spoilers (`NIS_GTR_12`, `SUB_Impreza22b_98`, `FOR_FiestaST_14`)
     never out-vote the trunk mount. Roster-wide sweep across all `84` un-boned
     `Trunk/wing*` FH4 cars (`0` cars with `no_contact` at any radius):
     - `r = 0.005 m` (`5 mm`, physical base-flange contact; compare `SEAM_NEAR =
       0.003 m` vs `MOUNT_TOUCH = 0.020 m` in `damage/core.py`): **`47` pass
       `>= 0.70`** (`53 >= 0.50`). Isolates direct pedestal contact cleanly
       without sweeping in non-touching wing overhangs `6–15 mm` above rear
       quarter panels: `PON_GTOJudge_69` (`1.000` at 5 mm vs `0.202` at 20 mm),
       `CHE_CamaroSS_69` (`0.979` vs `0.389`), `TOY_MR2GT_95` (`1.000` vs
       `0.629`), `HOL_HSVGTS_11` (`1.000` vs `0.624`), `NIS_GTR_12` (`0.982` vs
       `0.813`), `TOY_CelicaST205_94` (`0.929` vs `0.557`), `FOR_FiestaST_14`
       (`0.889` vs `0.758`), `AMC_JavelinAMX_71` (`0.831` vs `0.656`),
       `AUD_RS3_11` (`0.830` vs `0.674`), `MAZ_Miata_94` (`0.807` vs `0.643`),
       `NIS_SkylineGTR_93` (`0.726` vs `0.380`), `SUB_Impreza22b_98` (`0.714` vs
       `0.723`), while keeping all `31` chassis/roof/quarter wings `< 0.50`
       (`AUD_2_SportQuattro_86` `0.479`) on `role 124`.
     - `r = 0.010 m`: `43 >= 0.70`; `r = 0.015 m`: `42 >= 0.70`; `r = 0.020 m`
       (`MOUNT_TOUCH`): `41 >= 0.70`; `r = 0.030 m`: `38 >= 0.70`; `r = 0.040 m`:
       `38 >= 0.70`.
     - Remaining borderline misses at `0.005 m / >= 0.70`: `3` wrap-around/hatch
       spoilers whose side arms also contact quarter panels/trim within `5 mm`
       (`FOR_RS500_87` `0.673`, `PON_TransAmGTA_87` `0.661`, `NIS_SilviaSpecR_00`
       `0.605`). Sibling wing companions (`wingLivery`, `wingCustom`,
       `wingEmblem`, `wingBadge`, `wingTrim`, `wingCustomLivery`) inherit their
       sibling wing's resolved owner (e.g. `ACU_NSX_16`, where Forza binds
       `wing_a_LODS0` (`2,716` tris) explicitly to `boneTrunk` and `wingCustom`
       (`2,596` tris) inherits `role 5`).
3. **`boneDoor*` parent-walk & mirror child-bone split (`fh4_doors.py`,
   `fh4/parts.py`, `damage/plan.py`):**
   - `door_origin()` walks `bone.parent_index` (+ `_skeleton.gr2` fallback) for
     both unskinned and skinned draws up to proved `boneDoor{LF,RF,LR,RR}`. Any
     bone/ancestor below `boneDoorLF`/`boneDoorRF` matching `boneMirrorL*` /
     `boneMirrorR*` routes to `mirrorL (40)` / `mirrorR (41)` (`101` FH4 cars,
     e.g. `for_gt_05` `+280` tris/side, `ACU_NSX_16` `+312` tris/side) with clean
     fallback to `doorLF/RF (31/32)` -> `chassis (38)` via
     `fh4_doors.MIRROR_BONE_ROLES` / `MIRROR_FALLBACK_DOOR` when a car has no
     mirror role `40`/`41`.
4. **Multi-component `Fenders` wheel-arch ribbons & flares (`fh4/parts.py`,
   `damage/hierarchy_gen.py`, `damage/plan.py`):**
   - Non-`boneHood` draws from `kind == "Fenders"` (excluding `trunkbay`,
     `wiper*`, `fender*lr`/`fender*rr`, and `undercarriage*` materials so wheel-well
     tubs remain on `chassis 38`) are tagged `FenderSection`.
   - Shared `hierarchy_gen.fender_wing_role(box, mid_z)` (used by both
     `hierarchy_gen._claim_fender_wings` and `DamagePlan._assign_fh4_fender_sub`)
     groups all strictly single-sided (`not lo_x < 0 < hi_x`, `|cx| >= 0.02 m`
     excluding centerline nose emblems/bridges) front-half (`cz >= axle_mid_z -
     0.1 m` in DSF `+Z`-forward space, retaining front fenders overhanging the
     A-pillar while keeping rear quarter flares on `chassis 38`) components into
     `role 33` (`+X` left) or `role 34` (`-X` right) without `box_votes`
     reversion. Across `757` 4-wheel FH4 cars: `621` cars claim `FenderSection`
     components on `33`/`34`, `373` cars retain centerline/rear components on `38`,
     `+37 / -0` cars gain swinging front wings, `0` door swing losses, and `0`
     wrong-side or rear-half pulls.
5. **Fixed chassis-mounted rear wings (`role 124`, `hierarchy_gen.py`, `plan.py`):**
   - Non-aero `FixedWingSection` draws (suppressed whenever `wing_fh4_*` active
     aero exists) populate `role 124` under `ROLE_TEMPLATES_266[124]`
     (`can_detach=True, has_body=True, has_collision=True, hinge=-1, axis_bits=0`)
     parented directly under `role 38` (chassis), matching vanilla's 5 chassis-
     mounted spoilers. In legacy host mode (`not self._host_free_mesh`),
     `DamagePlan._chassis_spoiler_pair()` verifies the donor's `role 124` record
     is unhinged (`hinge < 0`) and parented under `chassis (38)` before binding,
     falling back to `chassis (38)` on boot-mounted or hinged donor spoilers.
   - Across `757` 4-wheel FH4 cars: `role 124` moves `0 -> 124` cars (`0` bad
     parents `!= 38`, `0` bad hinges `!= -1`, max UPVH slots `22 -> 23 <= 32`;
     e.g. `AUD_2_SportQuattro_86` `10,370` tris, `DOD_ViperSRT10ACR_08` `8,560`,
     `CHE_CorvetteZR1_19` `6,024`, `LAM_LP7504SV_16` `4,886`, `CHE_CorvetteZ06_15`
     `4,612`, `DOD_ChargerDaytona_69` `4,140`).
6. **Full 759-car audit, paired `--host-free` builds & live `-Remote ocean`
   verification (confirmed-runtime):**
   - **759-car FH4 replay (`631ba9ba` vs after):** `667 / 757` 4-wheel cars
     updated (`2` 6x6 skipped), `0` errors, `0` UPVH invariant failures, `0` bad
     fender pulls, role-4 accessories `+51 / -0` cars, role-5 accessories
     `+166 / -0` cars, `0` PR #1415 `taillight_*` regressions, `0` PR #1418
     `glassR` regressions (`AST_VantageGT12_16` gains `glassR -> 5`), and
     `JEE_Wrangler_12` spare tire (`role 5 = 11,290` tris) untouched.
   - **Xbox controls (`5 / 5`):** `0 / 5` diffs (100% byte-identical UPVH and
     LOD role assignments).
   - **Paired `--host-free` builds (`9` cars / `18` `.dsfcar` packages:**
     `MER_SLSAMG_11`, `for_gt_05`, `AUD_2_SportQuattro_86`, `FOR_SVTRaptor_12`,
     `JEE_Wrangler_12`, `ACU_RSXTypeS_02`, `FOR_14_FiestaGRC_17`,
     `CHE_CorvetteZR1_19`, `DOD_ViperSRT10ACR_08`): all `18` pass
     `dsfcar.validate == []` and `upvh.lint_vehicle` (`0` UPVH/MODL/damage/
     hierarchy/hinge/UID/panel/glass issues); intact `picture.dds` is bit-identical
     on `8 / 9` cars (`JEE_Wrangler_12` differs by `13` bytes / `3` DXT5 edge
     blocks along a `6x27` px fender shut-line sliver from `FenderSection` draw
     order).
   - **Live `-Remote ocean -Damage -DamagePanels` runs (`crashed=False`, `0`
     errors):**
     - Chase series: BEFORE `ocean-20261230-154205` vs AFTER
       `ocean-20261230-154223` (`328=MER_SLSAMG_11`, `329=for_gt_05`,
       `330=AUD_2_SportQuattro_86`). `MER_SLSAMG_11` (`observe-18`) removes the
       floating `1,922`-tri silver active spoiler from the empty trunk cavity;
       `AUD_2_SportQuattro_86` (`observe-97` vs `observe-99`) detaches
       `trunklivery` cleanly with `trunk (5)` and detaches the Group B rear wing
       on `role 124`.
     - Front/left series (`-Views front,left -Palette 0`): BEFORE
       `ocean-20261230-155826` vs AFTER `ocean-20261230-155838` (`329=for_gt_05`,
       `330=AUD_2_SportQuattro_86`). `for_gt_05` (`observe-48` vs `observe-35`,
       `observe-38` vs `observe-25`) detaches the entire front fender + wheel-arch
       ribbons cleanly with `role 33`/`34`; `AUD_2_SportQuattro_86` (`observe-96`
       vs `observe-85`, `observe-95`) detaches both the Group B front fender
       flares (`role 33`/`34`) and fixed rear wing (`role 124`) while leaving
       wheel-well liners intact on chassis `38`.
