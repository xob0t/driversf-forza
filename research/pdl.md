# Collision shapes in the two vehicle formats

This is a read-only survey. The converter still uses the mapped donor
primitives described in [damage](damage.md#collision-hull-210).
There is no new collision parameter or conversion rule here.

Run against the 721-car batch at 9e7c2aa0 with the original car archives,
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
agrees within 10 µm on all faces. Even the AABB half-diagonal only
predicts 2,263 of the 2,751 vanilla panel radii within 10 µm.
This rules out using these vertices' raw extents as an exact exporter
rule. The root recomputation above does not imply every panel gets the
same treatment. Detached panel contacts and break thresholds still
need separate evidence.
