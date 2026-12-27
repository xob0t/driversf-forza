# Exhausts without donor anchors (#64)

## Record traversal and templates

Confirmed-static on PC 1.04. The walk at `0088EFB4..0088EFD2` compares
the **dword** at record+0x0C with zero. It advances by the +0x14 subtree
size on zero and by one record otherwise. A marker may be correctly
serialized and still be invisible to this parser. On 161 the childless
exhaust parts have zero there. All 184 vanilla role 15/136 parents with
children have exactly 4 and only role-77 leaves. All six without children
have zero. Set 4 only when converting such a bare exhaust part into a
parent. Leave a chassis parent's word intact. Simulate the walk again
on the result and reject the entire addition if even one leaf is skipped.
This establishes the traversal test and one specific vanilla layout.
The general meaning of bit 2 remains open. A scan of direct memory
`test/and [reg+12],4` and `bt [reg+12],2` in 00860000..008FFFFF found
no further direct bit reader. Loads followed by register tests are outside
that check.

The 289 vanilla exhaust markers have 11 distinct 12-byte tails. Within
each of 150 vehicles all its type-3 tails agree. Every exhaust record can
be reproduced from the same car's seat or role-92 leaf including that
tail, replacing role, pop counts and marker index. The converter checks
the actual unused fields too, including +0x28..29 = FF 00, +0x2C = 3 and
+0x3C = 0. Without a compatible template it keeps the hierarchy unchanged.
The donor's other marker table payloads stay attached to their records.

## Source, body and emitter order

Trace the existing detector's opening bands through refinement and x
sorting. For fallback pipes retain the original subsection and triangle
number when selecting a connected component. Compare the ordered packed
positions and quaternions to the detector before using the labels.
Every opening must belong to one section and one damage pair. In a split
exhaust section require that pair on its entire half at every emitted
level where present. The split is exactly DamagePlan.assignment's
centroid x > 0 partition. The labels come from the assignment itself.
Only side-assigned exhausts and fixed rear bumper sections are supported.
Neither depends on cabin geometry. Require the actual s9 binding to agree
and resolve one part with a body in the edited hierarchy.

`0088EA98` reads spec+0x4931. Slots at +0x39A0 have stride 44 and
hold position plus spec+0x35F0, quaternion, ancestor body, record number
and enabled byte. Four fit before +0x3A50. Preserve x order even in
preorder and validate every final record, parent index, UID, body and
packed entry. Reports use the parent's UID, role, slot and model since a
later light pass may renumber records. The matched Pantera and Z06 have
parents 10,10,14,14 and bodies 2,2,3,3. A three-light fixture using
`generated_lights.rebuild` at 9ba4f51c moved those parents to
11,11,15,15 with identical identities and entry order. The synthetic
4+2-key track in `tests/test_exhaust_mounts.py` stays on the same part
as its record moves from 7 to 11 and then 13.

`00551058..00551163` uses the first slot for a longitudinal projection
stored at sound+0x6C. With no slot the active vehicle path defaults to
1 m. `00551190` places B along the negative vehicle forward axis using
this scalar. It does not pan B to one side of a twin exhaust.
`00882083` checks each slot via `008738E0` before emitting effect 13
at `008821BF`. A missing body or a body state >= 4 at
`[vehicle+0xC04]+60*body+44` inhibits emission when that table is active.
Smoke and spatial sound need independent checks.

## Offline replay

Run `uv run python tools/re/exhaust_survey.py <baseline>/work --json out/owners.json`.
Use the pre-change 721-car batch at 9e7c2aa0. This reads full chunks,
reconstructs placement before VO3D settling and runs the damage planner
for the full levels, then compares the marker edit before and after
preparing the filtered exterior. These are assignment and UPVH checks.
The cached source body lacks conversion-time plate and trim edits.

All 21 unanchored ports use 1,3,4,5. Full-first and filtered exterior
checks agree. 35 new leaves on 18 ports include 12 on role 136,
11 on 15 and 12 on 38. All 18 route Exhaust to B, including the Beetle
which also uses Exhaust for A. The other 700 ports retain the donor path.

| Parents | Ports |
| --- | --- |
| 136 and 15, two per side | DET_Pantera_71, CHE_CorvetteZ06_02 |
| 136 and 15, one per side | ALF_33Stradale_68, ALF_Montreal_70, AMC_JavelinAMX_71, CHE_Corvette_53, CHE_CorvetteGrandSport_96, CHE_CorvetteZR1_70, LEX_SC430_02 |
| 136 | FOR_Coupe_40 |
| 38 | CAD_Eldorado_59, CHE_Corvette_60, HON_IntegraR_00, KIA_ForteKoup_10, SCI_tC_05, SCI_tC_12, TOY_CelicaSSI_03, VW_Beetle_04 |

The bus and Stingray 67 have no detected tip. The Volt's opening is real
but its FM4 audio uses ElectricDirect on B and ElectricWet on A. Vanilla
250 has no role 77. Restrict new markers to stock combustion configurations
1 through 5 in Data_Car.EngineConfigID, preserving unknowns and hybrids
([engine sound](engine-sound.md#electric-and-hybrid-cars-497)). This guard
does not classify a hybrid as petrol-free.

## Headless controls (confirmed-runtime)

Two matched v4 builds used the same car order, palette and views.
`vm2-20261220-200350` ran the baseline and `vm2-20261220-201007`
the insertion build. A diagnostic copy of the sound logger recorded
the two scalars at sound+0x68/+0x6C and the parsed slots from the
vehicle spec. The smoke probe logged the return value of 008738E0
at 00882083 without changing it. The Lua views cycled through intact,
fullVisualDamage, forceOpenPanels and removeAllPanels.

| Car | Zero-based parent indices | Runtime records | Bodies | B after (m) |
| --- | --- | --- | --- | ---: |
| Javelin | 10, 13 | 11, 14 | 2, 3 | 2.273829 |
| Pantera | 10, 10, 14, 14 | 11, 12, 15, 16 | 2, 2, 3, 3 | 1.836996 |
| Eldorado | 3, 3 | 63, 64 | 0, 0 | 2.870005 |
| Corvette Z06 02 | 10, 10, 14, 14 | 11, 12, 15, 16 | 2, 2, 3, 3 | 2.275200 |
| Corvette 60 | 3, 3 | 46, 47 | 0, 0 | 2.449349 |

Each started with zero slots and B = 1 m. All 14 enabled slots matched
the archive order, record and body. Positions agreed to the precision
of the logged offset (5 decimal places). B agreed with negative slot-zero
z within 0.06 mm. The Pantera's outer z is −1.836965 m and the inner
−1.819377 m. This distinguishes the first slot from the inner pair.
The ten slots on bodies 2/3 returned 1 intact and 0 at state 4. Both
chassis pairs continued to return 1. The Volt retained zero slots
and B = 1 m. The RS5 kept two slots and B within 0.01 mm of the
baseline 2.454040 m. The [paired views](https://github.com/xob0t/driversf-forza/issues/64#issuecomment-7891049318)
show intact smoke. This measures spatial routing and smoke, with no
separate backfire event or audio waveform capture.

In `vm2-20261220-201416` the same archive had only the new role-15/136
parent words changed back to zero. The Javelin and Pantera retained
the serialized leaves but both loaded zero slots and B = 1 m. The
Eldorado and Corvette 60 controls retained both chassis slots. The
Z06 words were also cleared in this archive but it was not probed.

The coordinator's joint production build at 791e792a
(`animation-merge-check/out/joint-production`, `joint-prod-check.log`)
passed seven builds and lints. With generated lights the Z06 parents
became 13,13,17,17. The Pantera kept 10,10,14,14. All eight markers
remained reachable with identical payloads, roles, bodies, slots,
models and UID counters after allowing for different spool IDs.
