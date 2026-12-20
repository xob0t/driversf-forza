# DSF marker consumers (#394)

Confirmed-static on Driver.exe 1.04 unless stated otherwise.
`uv run python tools/re/marker_roles.py --work out/build/work --json out/marker-roles.json`
compares the 150 vanilla hierarchies with the 721 ports at 9e7c2aa0.
It groups by role, in **marker table order**, and compares xyz bytes to
the donor for each occurrence, including the paired attachment xyz.
The walk reaches all 3,838 vanilla markers. Repeating the traversal
on each port (`_markers`, counting the last tuple field) reached all
18,486 port markers. The 10,568 outside roles 10/11/47/77/85/86 keep
their donor positions. Another 4,225 keep both copies of attachment
positions. Attachment byte +0x18 is 0 on all 1,418 port records for
role 85 and 1 on all 2,807 for role 86.

## Two lookup paths

`0088E310` walks records in preorder, skipping a whole subtree on a
zero dword at record +0x0C (0088EFB4). At 0088E460 it writes the
record number at spec+0x4554 + 4 × marker index. This mapping and the
five dedicated cases below are separate operations. A role absent from
the five cases can still have downstream consumers.

`0088D230` scans that map using the byte at header+0x28, compares type
and role, and selects an occurrence in table order. `0088C920` fills
a 44-byte result with position, quaternion, body, record and validity.
`0088D2B0` collects multiple matches up to a caller-supplied count.
`0088D3B0` has a steering lookup at 0088E10A. The marker table itself
is at spec+0x486C. Offsets below are relative to the spec.

| Dedicated role | Vanilla / ports | Storage and use |
| --- | ---: | --- |
| 47 | 149 / 729 | +0x37E0 and +0x37F0, steering. See [cockpit](cockpit.md). |
| 63 | 149 / 721 | +0x3B84 pose, +0x3BA8 record, +0x3BAC valid. No further direct use of this cache found. The independent lookups below do read 63. |
| 77 | 289 / 1,515 | +0x39A0, stride 44, count +0x4931. Smoke and sound B. See [UPVH](upvh.md#exhaust-markers-confirmed-static-fix-confirmed-runtime). |
| 81 | 142 / 697 | +0x3B00 position with model offset, +0x3B10 quaternion, +0x3B20 ancestor body, +0x3B24 record, +0x3B28 valid. Engine sound A and the effect path at 008811F7 → 00881304. |
| 87 | 0 / 0 | +0x3A50, stride 44, count +0x4932. Distinct from the two attachment roles. No vanilla instance to test. |

### Engine sound A (confirmed-runtime for the forward case)

00550F2F reads +0x3B00 on the active vehicle path. After taking the
world-space difference and testing the forward dot product, it stores
the **length** of a forward vector at sound+0x68. The other branch sets
+0x78 and uses the 1 m default. B projects the first exhaust slot along
the negative forward axis. These two calculations differ.

In headless run `vm2-20261220-200350` the Eldorado's cached engine
position was (−0.06214, 0.14791, 1.59195) m, length 1.60001 m,
and A was 1.600090 m. The Volt's (0, 0.32677, 1.54950) m has length
1.58358 m and A was 1.583490 m. Both lengths agree with the measured
scalar within 0.1 mm. The Javelin and Pantera had
zero vectors and A = 0. These are the sound object's spatial scalars.
Selecting the engine audio bank is a separate decision.

## Damage and glass

00885086 reads state before and after 0089B070. On a transition to 3
for type 1 or 6, the byte table at 00885130 and jump table at 00885114
select a marker from **the damaged part's role**. The call at 00885109
is conditional on a separate suppress byte. 00882E2D queries the first
type-3 match and exits when invalid. On the effect path 00882DF0 builds
a transform from the marker and dispatches effect 3 via 00498F60 and
00499170. The routine also calls sound function 00540060. This does
not establish that sound and particles use the same position.

| Part role | Requested marker | Vanilla / ports |
| ---: | ---: | ---: |
| 8 | 63 | 149 / 721 |
| 38 | 64 | 122 / 625 |
| 31 | 65 | 143 / 699 |
| 32 | 67 | 142 / 682 |
| 54 | 66 | 1 / 0 |
| 55 | 68 | 1 / 0 |
| default | 0 | 85 / 240 |

The default leaves EAX zero. The nonzero test at 008850F4 updates a
flag and does not guard the call. Thus a zero role can still be queried.
74 of 85 vanilla zero markers are under roles 54/55. This alone cannot
assign each one a particular side. Only spool 167 has roles 66 and 68.
Separate calls at 005B61BD and 005B61D7 request 63 and 64.
A handle-based placement for 65/67 would miss the glass damage consumer.
An insertion or movement experiment should check each window, the
first-match rule on repeated 63s and missing/default markers.

## Other lookups

* 10/11 and 57/58 go through the seat lookups at 005606C5..0056074E
  and 00561CA0..00561D01. Roles 57 and 58 each occur ten times in
  vanilla and six times in the ports.
* 45/46 are vehicle coupling points. 0088F06D and 0088F0E9 cache them
  at +0x3B2C and +0x3B58 with model offset, then derive vectors at
  +0x3BB0 and +0x3BC0. If neither exists a hull-derived fallback sets
  46 valid. 0087E0C0 tests the role-45 validity byte at +0x3B54 on
  either vehicle before calling 0087BC30 with the corresponding owner.
  0087BD4B and 0087BD93 read the two points via 0087E610 and 0087E6D0.
  Only the old rig (285), modern rig (286) and C10 tow truck (287)
  carry 45. 140 vehicles carry 46, 127 under front bumper role 35.
  The ports have zero of 45 and 679 of 46.
* Role 1 (five vanilla, one port) at 0088F328 supplies +0x3BD0 with
  model offset or a hull-derived fallback. 0087C7F4 reads that vector.
  All five hang from role 35. Its precise interaction remains open.
* 0051DB8C requests up to four role-48 transforms. 0051D5B0 passes
  positions and directions to 00499170. Only the tanker trailer (131)
  carries them, three along the top at y = 2.2248 m. No port has one.

## Attachments

All 296 role-85 and 579 role-86 markers have an attachment row with
the same xyz bytes. Attachment +0x18 is 0 for every 85 and 1 for every
86. 141 rows of 85 coincide exactly with 71 and 140 with 72. The other
15 have neither match. No 86 shares position with another role.

008D5AE6 calls 008E8950. It reads the u16 at [spec+0x4850]+0x50 and
iterates rows at spec+0x4894, stride 32. 008E8A04 filters on the
requested kind at row+0x18. 008E8BA3 calls 008A1990, which allocates
from two groups of 16 objects. 0089FC10 stores the attachment vector
at object+0x804, kind at +0x858 and initializes a history of 32 matrices.
This path uses the attachment row directly. Moving just the marker
would miss it. The rendered effect and its activation need a runtime
control before generating positions or binding exterior part UIDs.

## Unresolved

For 69/70, 71/72, 73/74, 75/76 and 92 no dedicated position consumer
was established by the traversal, marker map, direct lookup callers or
direct displacements of +0x486C. Lamp, mirror and chassis ancestry
alone cannot prove a runtime purpose. The marker table pointer is also
copied to vehicle+0xAB8 at 008767D7. Indirect accesses remain possible.
Preserve every unresolved role, occurrence, binding and paired row.
No marker placement changes follow from this survey.
