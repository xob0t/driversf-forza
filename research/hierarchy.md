# Assembling vehicle hierarchies

December 2026, confirmed-static. [UPVH](upvh.md) describes the format,
[damage](damage.md) the transform stack and panel bindings, and
[host-free](host-free.md) the broader plan. The writer lives in
`formats/upvh_writer.py`. Only the offline survey and tests call it.
The converter still selects and edits its donor.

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

Each node owns the template record, its indexed entries, its collision model
and its ordered children. Flattening writes the record count, subtree sizes,
wheel-descendant bit, nine table counts and indices, both animation counts,
and the PDL header, lengths and record offsets. Hinge pops and the direct
type-1 child bit come from `upvh.tree_fields` **after** assigning hinges.
Part UIDs are written in swapped order. Unknown record and header words,
table payloads, animation descriptors and keys remain explicit input.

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
  by an unreferenced model at 2,960, both relative to PDL+16. All 24 models
  survive. Dropping the last model or counting only references loses data.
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

## Before integration

Run paired builds and damage tests in the VMs before changing conversion.
Check exhaust smoke and backfire, emitter B, detachment on both sides,
forced opening and removal, and the four-slot case. Confirm sound and
propulsion separately for hybrids. These experiments check data and
serialization only. They do not establish runtime use of exporter words,
the unidentified marker and attachment roles (#394), or panel playback.
GR2 mesh ownership, animation playback and the type-17 planner remain
separate work. No new game or converter behaviour is enabled here.
