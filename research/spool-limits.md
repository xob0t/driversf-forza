# Vehicle spool size limits

Updated: 2026-12-21

Where `Driver.exe` 1.04 sizes the memory a spooled vehicle uses, which of
those sizes a bigger VEHC can hit, and how to raise each one. Addresses are
VAs (image base 0x00400000, RVA = VA - 0x400000). Evidence levels follow
`dngvehicles.md`. Everything here is confirmed-static unless marked
otherwise; see "Test results" for what was tested in game.

Ghidra runs used `tools/ghidra/SpoolExplore.java` (ExploreAddresses plus
`dec:`, `asm:` with instruction bytes, `refs:`, `scalar:` and `range:`
modes) against the `-b` project copy. Outputs are in `out/ghidra/spool-*`,
`gfx-range`, `chunkreader`, `modl*`, `uidlist*`, `poolasm`, `buf280`.

## Summary

| Limit | Vanilla value | Hit by a bigger VEHC? | Raise by |
| --- | --- | --- | --- |
| NONR buffer per slot | SSLP +0x08/+0x0C/+0x10: 0x6D000, 0x1000, 0x1000 | yes, heap overflow if NONR is larger | data: SSLP header |
| Shared spool read buffer | 0x280000 static, heap above that | a failed larger allocation falls back to the smaller pointer | `dsfcars.asi` `[archive]` provides one 32 MiB static buffer for larger v4 VEHC reads (#578) |
| Entries per CHNK | 1100 | DRSP children (submodels + buffers + materials), root entries | code: `dsfcars.asi` `[archive]` (below); without it the root caps the archive at 365 vehicles |
| File positions | below 2 GiB (signed clamp in the seek) | archives past about 480 ported cars | code: `dsfcars.asi` `[archive] large_files`, up to 4 GiB |
| Graphics pool slot, kind 0 | 239,664 bytes, 1872 range nodes | only with far more render objects (about 1800) | code: `.data` table |
| Graphics pool slot, kind 1/2 | 4 MiB, 32768 nodes | no | not needed |
| Vertex and index buffers | exact size, D3D9 managed pool | no fixed cap; indices are always 16-bit | not needed |
| Deferred resource-reference list | 16384 entries (`ResourceManager +0x157AC8`, resolved every frame by `0x00BAE790`) | no: vanilla + 721 cars peak under 1800; worldlod exceeds it | not needed for vanilla world (DSF Enhanced's `PendingResourceReferences` raises it; **do not** NOP the increments — `0x00BAE790` reads the list) |
| Pending-submodel hash table | 15,000 inline nodes (`[0x019BBA74] + 0x30`), no bounds check in `0x008CCAA0` | no on vanilla world (7,564 peak during `GEGR`); worldlod's 21,988 `GEGR` SBMCs overflow into the bucket array at `+0x57E50` (#542) | code: `dsfcars.asi` `[render] submodel_table` allocates overflow slabs at `0x00BBBE9B` (stands down if DSF Enhanced's `SubmodelTableExtraNodes` patched it first) |
| Resource hash arena | 45,000 inline nodes (`ResourceManager` `0x01732BF0` `+0x20000..+0x127AC0`), no bounds check in `0x00BAED90` | reached 41,578 / 45,000 (92.4%) at 60 slots with 721 packages; node #45,001 overwrites `free_head` (`+0x127AC0`), `bump_cursor` (`+0x127AC4`), and `deferred_ptrs[0..3]` (`+0x127AC8`) (#678) | code: `dsfcars.asi` `[render] resource_arena=1` allocates lazy 4,096-node overflow slabs at `0x00BAEDB2` / `0x00BAEEF5` (stands down if DSF Enhanced's `ResourceArenaExtraNodes` patched `0x00BAEDB6` first) |
| Slots per kind | SSLP +0x18: 35, 2, 2 | not for detail; yes for how many models are held at once (traffic) | `dsfcars.asi` `[archive] vehicle_slots` (default 50, at most 60, the slot handler arrays' 64 less the other kinds' 4; it raises the SSLP byte, graphics pool 9, the spool object's ID pools, the scene-model providers' wrapper storage and object pool 0x16, the MODL provider's records, the sound manager's bank list, Wwise's default pool; `traffic.md`, "The spool slot limit", #566) |
| Draw queue | 16384 draws per frame, all objects together (not per car) | no: no ported car comes near the vanilla per-car maximum; dsf_enhanced's worldlod world fills it, and an unchecked replay then overruns the queue (an `INT3` or a write to address 0) | code: `dsfcars.asi` `[render]` drops the extra draws; DSF Enhanced's `DrawQueueEntries` raises it ("Draw queue" below) |

The MDXN size itself has no separate limit. The 0x29B000 MDXN crash was
first blamed on the 0x280000 read buffer path; the pad tests ("Test
results") ruled that out, and the UID scheme of that build is the likely
cause.

## FUN_005A0DE0 measures SSIC, not vehicles

FUN_005A0DE0 does not record the largest MDXN and NONR across the root
entries, as was first read. FUN_005A11E0 calls it with the SSIC
entry index, and FUN_008FC5C0 opens that entry as a nested CHNK, so it walks
SSIC's two children: MDXN 0x9CB800 and NONR 0x13EAA0. The results land at
spool object +0x72F0/+0x72F4 (FUN_005A11E0 runs with `this` = object +0xC)
and only size SSIC's own load. Nothing about vehicle VEHC sizes comes from
there.

## Spool object layout (vehicle package)

The object FUN_005A1B40 constructs is 0x734C bytes, one per package type
(spool manager array, FUN_0059D740 `type * 0x734C`). Vehicles are package
type 0 (FUN_005A1520). Fields used below:

| Offset | Meaning |
| --- | --- |
| +0x14 | root chunk reader (0x5618 bytes) |
| +0x562C | SSIC handler |
| +0x5630 | slot handlers, 64 pointers, count at +0x5730 |
| +0x5734 + k*0x104 | per-kind slot lists, 64 pointers, count at +0x100 |
| +0x72F8 / +0x72FC | SSLP header / records |
| +0x7300 | package type |

## NONR buffer per slot (confirmed-static)

At package init (FUN_005A2470 state 4), FUN_005A1420 creates one handler per
slot. For kind k it reads the u32 at SSLP header +0x08 + 4k and passes it to
FUN_0059F9C0 (`ECX = Engine+0x15C`, args: out, package type, 0, NONR size,
slot index). That builds a SceneModelType2 (vtable 0x00E37118), and
SceneModelType2_InitializeResourceProviders (0x00858CD0) allocates the NONR
buffer once with FUN_00859410: `_aligned_malloc(size, 0x80)` (no allocator is
passed, so it is the CRT heap).

On every load, FUN_00858A70 copies the VEHC's NONR into that buffer:

```c
_memcpy(*(void **)(model + 0x14), entry_data(i), entry_size(i));   // no capacity check
```

So the SSLP header fields are:

| Offset | Value | Meaning |
| --- | --- | --- |
| +0x08 | 0x6D000 | NONR buffer, kind 0 (largest vanilla NONR 0x6CE30) |
| +0x0C | 0x1000 | NONR buffer, kind 1 (largest 0x480) |
| +0x10 | 0x1000 | NONR buffer, kind 2 (largest 0x620) |
| +0x14 | 0 | kind 3, unused |
| +0x04 | 0xEEB102 | read by no code found (scalar scans of 0x72F4/0x72F8 cover every SSLP accessor). 35 x 0x6D000 + 2 x 0x1000 + 2 x 0x1000 = 0xEEB000, so it is probably the packager's total plus 0x102 |

FUN_005A0AF0 also reads +0x08 + 4k, only for a float load estimate.

**Raise by data.** Set +0x08 (and +0x0C/+0x10 if interiors or exteriors
grow) to the largest NONR rounded up to 4 KiB. Cost: 35 x the kind-0 value
of heap, allocated at boot (0x100000 would cost 35 MiB of the 2 GB address
space vanilla 1.04 has; it is not large-address aware, `exe-vehicles.md`). A NONR larger than the buffer overruns the heap block. Note
that the cloned Desanne's NONR is 0x6C8D0 and the e5-big clone's is 0x6CF70,
only 0x90 bytes under the vanilla limit; a converted car with a bigger UPVH or
MODL will cross it.

## Shared spool read buffer (confirmed-static)

A type-2 model reads its whole VEHC into one shared buffer before parsing
it (FUN_00858870, then SceneModelType2_Poll state 3 opens the CHNK in
memory). The buffer:

- static: 0x0145A7D0, 0x280000 bytes (ends exactly at the owner variable
  0x016DA7D0);
- FUN_008FC910: if the read size is above 0x280000, `_aligned_malloc(size,
  0x10)` a heap buffer (pointer 0x016DA7D4, size 0x016DA7D8) and use it
  instead;
- FUN_008FC980 returns the heap buffer when there is one, else the static
  one; FUN_008FC8B0 frees the heap buffer when the load finishes.

The read size is `align(align(size + align4(name_len), 1 << align_log2),
0x800)` (FUN_008FB720), so a VEHC payload up to 0x27F000 with a short name
stays on the static path.

**Allocation failure (#578, confirmed-static).** FUN_00858870 acquires the
shared owner through FUN_008FC870. If the allocation in FUN_008FC910 returns
null, FUN_008FC980 returns 0x0145A7D0 anyway. The read at 0x008588B7 still
uses the full rounded size. This can overwrite the owner and adjacent data.
The package hooks (`h_read_size`, `h_read_entry`) serve the same span.
Neither the earlier successful padded read nor a large-address-aware process
guarantees an allocation at the next load. No allocation failures were
induced.

Every root entry read whole in the shipped `.sp` files
is at most 0x280000 (largest: menusmaster 0x26C000, MegaMesh
0x21F800, vehicles 0x193000), and SSIC's 9.8 MB MDXN is streamed one DRSP
at a time (each DRSP under 0x258980) through the type-1 path, where
FUN_008FC860 returns the same 0x280000 threshold. The packager evidently
kept every read under 2.5 MiB, so the heap path is probably never exercised
by vanilla data. Any code that keeps a pointer into the VEHC buffer after the
load would read a reused static buffer in vanilla but a freed block here. I
did not find such a pointer; this was the main hypothesis for the e5-big
crash. The pad test passed ("Test results") on the successful allocation path.

### Vehicle roots v4 (#578, confirmed-runtime)

`archive.vehicle_buffer_v2` covers **0x2000000 bytes inclusive per rounded
VEHC read**, kinds 0, 1 and 2. Packages with a peak above 0x280000 and
through 0x400000 keep the original `archive.vehicle_buffer_v1` requirement.
The updated plugin advertises both. Older v1 readers reject larger entries
when they check the root table against their own buffer size.

`g_vehicle_buffer` in `tools/asi/src/mod_archive.cpp` is one page-aligned,
zero-initialised array in the plugin image. It takes 32 MiB of address
space per process (28 MiB more than v1), independent of slots or car count.
A process that cannot map the plugin never opts into the new format.

The calls below are the only changed buffer sites. `dsff xref call` on
0x008FC910 and 0x008FC980 also finds the independent 0x0065A4xx,
0x008578xx/0x008584xx and 0x00BB92xx/0x00BB95xx paths. All retain their
original allocator and getters. The type-1 threshold at 0x008FC860, the
shared routines' 0x280000 compare at 0x008FC92B and 0x0145A7D0 pointer
at 0x008FC9A3, SSIC streaming, NONR, pools and draw counts stay unchanged.

| Type-2 VA | Original call | Replacement |
| --- | --- | --- |
| 0x00858896 | 0x008FC910 | Select the module buffer for a larger VEHC in the vehicle root and skip heap preparation. Forward other requests. |
| 0x008588A1 | 0x008FC980 | Return that buffer for the current owner, before the read at 0x008588B7. |
| 0x00859109 | 0x008FC980 | Return the same buffer for the in-memory CHNK open at 0x00859117. |

The slot's +0x548/+0x54C hold its reader and index (0x00858880..8C).
Acquisition at 0x00858874 serialises the selection until release at
0x008591D8. On every new acquisition the slot makes the selection again.
The plugin pointer never enters the game's heap field at 0x016DA7D4.
Package reads still wait at the poll at 0x008590CC, including asynchronous
reads. If the optional uncached bounce buffer fails, the normal file handle
can read straight into the selected buffer.

**Content and installation contract**

* Use uncompressed outer CHNK version 4 exactly when any VEHC read exceeds
  0x280000. Keep ordinary roots and inner CHNKs at version 3. Compute the
  span above in wide arithmetic before accepting it. Reject name lengths
  over 252 (`ADD CL,3` at 0x008FB74D), shifts above 31 (`SHL EAX,CL` at
  0x008FB747), spans past EOF and reads above 0x2000000. The sector is
  0x800 (0x00857665). Package reads can pad the final sector. Merged reads
  require a sector-aligned offset and the full rounded span in the file.
* Require the marker, enabled `[dsfcars]` and `[archive]`, and the 1.04
  executable. `car.sp` also needs `packages=1`. An older plugin's
  `pkg_open` requires v3. Vanilla 0x008FB0E0 returns -1 for v4 and
  0x008FC166 branches to failure before loading the table. Earlier
  `h_poll` also requires v3.
* Keep the live `Install\dngvehicles.sp` intact. Stage a merged v4 file
  separately and set `[archive] vehicle_archive` to its game-relative
  path. Do not put it in the ordinary redirect list. The plugin checks
  the declared length, root table, read limits and large-file support
  before redirecting. It holds a read-only handle and reopens that same
  file with Driver's I/O flags at 0x0085AC1E, only during the vehicle
  spool open at 0x005A13C4. Failure leaves the original file route in use.
  Only the reader of that successful redirect accepts v4 in `h_poll`.
* The marker describes the DLL on disk. At runtime, the reader and slot
  patch sets must succeed. The plugin rechecks the live hooks before
  publishing extended entries and before dispatching larger reads.
  `h_read_entry` checks the destination and slot caller on both routes.
  A mismatched package is left out before its indices reach SSLP/VSCT.
  At 0x008588BC the slot advances even if the read returned null. If the
  hooks change after validation, a refused large read clears the CHNK
  header in either known spool buffer to prevent reuse of an old car.
  This cannot guarantee recovery from a conflicting hook mid-load.
  No plugin can protect a manually substituted oversized v3 archive when
  the runtime is absent.

**Offline checks** (`tools/asi/build.ps1 -Test`, 1.04 image). The vehicle
buffer fixture runs 0x00858870 with real ownership and release and a
stand-in file layer. All three kinds transferred through both routes at
0x280800, 0x281000 and 0x2000000, with the expected final byte, no heap
pointer, correct kind-0 ID edits and ordinary buffer reuse on the same
slot. It checks changed sites, disabled support, wrong versions, arithmetic
wrap and the first byte past capacity. A 1,101-entry v4 fixture puts
the only extended read in the first side-table entry. Poll accepted that
entry and refused a second table with one extra payload byte requiring a
sector past EOF. Both buffer destinations rejected a stale CHNK after
a late refusal. A separate 12-car build had ten v4
packages and two ordinary v3 controls (Durango and Beetle). All 20 larger
entries, 0x2AA000..0x3F1000, matched byte for byte on each route including
package ID edits (`out/vehc-match/real.log`, `out/vehc-match/dsfcars.log`).
These checks do not exercise a live game's asynchronous disk or renderer.

#### 32 MiB and high-resolution textures (2026-12-21)

The ceiling is a build budget. In VM1 run `vm1-20261221-000036` a test
plugin with this capacity loaded five enlarged packages and a control in
traffic with damage enabled. Repeating BC blocks in existing DDS textures
made real reads and uploads. The Genesis and Trans Am each read exactly
33,554,432 bytes. All seven visits completed. In a separate 128 MiB trial
(`vm1-20261221-000822`), the guest had only 113 MiB free at its lowest.
These tests used 1.04 with large address awareness, 4 GiB guest RAM and
1 GiB virtual graphics memory. A successful read gives no guarantee about
the residency of many such cars in a busy scene or a long session.

**Roster projection.** Starting with 721 reports at 21a1bdd0, 39 cars
dropped four calipers each and 152 lost texture levels (52 outside the
calipers, with overlap). Rebuilding the 172 affected cars with up to
10 MiB retained the 156 calipers and all those levels. That leaves 46
cars with no attempted calipers, including drums and missing source parts.
The increase cannot supply missing geometry or establish a hub binding.

For each car take the full-detail entries, replace the primary 512-square
body and cockpit DDS dimensions with 2048 square and do the same for the
410 digital dial textures. Retain format and mip count. Each level costs
ceil(width/4) times ceil(height/4) blocks of 8 bytes for BC1 or 16 for
BC3, plus one 128-byte header per texture. Recompute the enclosing CHNK
layout and the rounded reads. The 2,163 reads average 17.63 MiB per car
in total. The largest single read is 15,126,528 bytes on HOL_HSVGTS_11.
The old packages averaged 8.00 MiB including 0.27 MiB beyond the work
chunks. This gives the installer's estimate of 18 MiB per new package.
See `out/vehicle-limits.csv` and `out/texture-scenarios.csv`.

**Confirmed-runtime.** A seven-car build matched the projection on all
21 reads, with four calipers on each car. The staged archive runs
`vm1-20261221-002838` and `vm1-20261221-003158` used the updated plugin
with the old and new car data respectively. Both completed five cockpit
visits. Peak private memory went from 1,199 to 1,331 MiB and peak guest
GPU use from 364 to 414 MiB. The builds also differ in GUI staging, so
these short runs cannot isolate the memory cost of the textures.

#### Matched builds and in-game reads (2026-12-20)

The standard batch options now select the plugin buffer and damage.
The standalone converter opts in with `--vehicle-buffer`. A batch with
`--port "--mdxn-limit 0x2C0000 --damage"` still uses the stock read limit.
The explicit MDXN option sets the same per-kind budget as before, separate
from the rounded read check. The outer version is decided again at write
time from the final entry layout, after variants, retries and ID changes.

Paired batches against 00a5f014 used the same hosts, sources and IDs.
These are targeted cases, not a projection for all 721 models.

| Inputs | Stock read limit | Extended read limit |
| --- | --- | --- |
| 12 cars with GUI and packages (`out/before`, `out/after`) | 562,221,056 B | 578,920,448 B |
| 599XX, MC12 Corsa, R18 TDI (`out/intbefore`, `out/intafter`) | 506,404,864 B | 510,877,696 B |

All 30 builds passed lint. The first group retained whole exterior cabins
on the 370Z, Ibiza Cupra, 250 GTO, Venom GT and Viper and recovered them
from the chase ring on the Country Squire, Sport quattro, S65 AMG, Jeep
Grand Cherokee SRT8 and GT-R. These ten retained 38 calipers. The Beetle
and Durango control chunks stayed byte-identical. The second group gained
12 calipers. The R18 kind-1 read grew from 0x266000 to 0x2D8000, replacing
the 4 mm cockpit reduction with the original mesh (181,035 to 213,177
indices). Some atlas mip reductions remain on the 370Z, Venom, S65 and R18.
The two render comparisons (`out/rc/vehicle-buffer`, `out/rc/intvehicle-buffer`)
showed 13 changed cars and no new flags.

An offline scan with `vehicle_limits.measure` covered all entries of the
721-car 4a60ab2a build and both sets of 15 (`out/roster-objects.json`).
The older roster predates the current materials and calipers. Of its 703
cars with cabin reports, 555 had whole cabins, 131 rings, seven rear halves
and ten LOD 1 interiors in the exterior. 720 cars used LOD 3 for the full
entry and one used LOD 4. All fit the stock buffer. This measures where
the old limits applied. Only the paired columns measure the effect of
changing the buffer on the same sources and code.

| Metric | Historical 721 | Stock 15 | Extended 15 |
| --- | ---: | ---: | ---: |
| Whole exterior cabins | 555 | 8 | 13 |
| Packages needing v4 by final read size | 0 | 0 | 13 |
| Peak kind-0 SBMC count | 414 | 458 | 462 |
| Peak mask-4 draws per pass | 153 | 184 | 192 |
| Peak kind-0 materials / methods | 23 / 184 | 36 / 288 | 38 / 304 |
| Peak kind-0 textures | 4 | 13 | 14 |

Replaying the first rejected whole-cabin attempt from each historical
worker log (`out/roster-read-replay.json`) gives 148/148 newly within
both size checks. Of those, 127 hit just the read limit and 21 also hit
the old MDXN cap. Rounded reads ranged from 0x281000 to 0x34E000 (F151).
Five other cars among 718 logged unclustered cockpit attempts crossed
the old read limit, all within 0x400000 (0x28A000 to 0x308000, R18).
That is 153 distinct potential upgrades at these two decision points.
These sizes precede final variants and the newer art and rotor decisions.
They do not establish that 153 current packages would require v4.

The S65 sets both paired submodel maxima. The paired body LODs did not
change. Draws share the 16,384-entry queue with other cars, passes and the
rest of the scene. The counters below measure actual pool use separately.
The number of current roster cars needing v4 and the change in total
archive size across that roster remain unmeasured.

All 72 vehicle payloads in the first group's 24 packages agreed with their
worker chunks and merged entries. Desktop and web assembly agreed on which
packages require the buffer. Removing just its capability from the plugin
set refused the ten v4 packages and accepted both v3 controls.

**Confirmed-runtime, PC 1.04, VM1.** With traffic, visual damage and
spool tracing, the stock-size merged control `vm1-20261220-014756` completed
five switches and cockpit visits. Driver peaked at 1,158 MiB private and
1,390 MiB sampled virtual. No larger buffer was requested.

The package run `vm1-20261220-015514` used vanilla Install data and
13 car packages, including an R18 remapped from 3 to 304. The plugin kept
all 13. All nine switches, damage calls and cockpit visits succeeded
(304, 5, 4, 3, 11, 1, 304, 4, 3). All 17 logged large reads matched
their serialized, sector-rounded sizes and used one address, 0x065A1000.
The R18 read 0x311000, 0x2D8000 and 0x31A000, covering all three kinds.
The largest was the Venom full entry at 0x3F1000. Driver peaked at
1,198 MiB private and 1,430 MiB sampled virtual. All 87 spool samples
had a null heap field. Peak pool 9 use was 149,408 bytes and 820 nodes,
pool 10 was 20,272 and 88, pool 11 was 111,584 and 382. This run used
different cars from the merged control, so the peak difference cannot
be attributed to the buffer.

In `vm1-20261220-022907` the plugin logged the real open of
`install\dngvehicles.sp` as `C:\Run\plugins\vehicles.sp (vehicle root v4)`
at 02:29:49.610. The harness recorded `vehicleArchiveOpened=true`.
All five control IDs (1, 2, 9, 4, 11) again switched, took damage and
entered the cockpit. All nine merged large reads matched the serialized
table, from 0x2AA000 through 0x3F1000, at one address 0x066A1000.
All 64 samples had a null heap field. Peak private and sampled virtual
memory were 1,181 and 1,397 MiB. Pool 9 went from 138,976 bytes and
748 nodes in the control to 142,464 and 771, pool 10 stayed at 20,272
and 88, pool 11 went from 108,848 and 369 to 111,584 and 382.
These short runs do not measure long-session growth or full replay.

## Exterior cabin packing

Kind 2 is the clean exterior. The read size for either buffer includes
the **VEHC** name and both rounds of alignment. The kind-2 MDXN cap, SSLP
NONR size and DRSP count remain separate checks. Graphics pool 11 has two
slots, each with 4 MiB and 32,768 nodes for resource records. It cannot
supply space for a larger read. See "Graphics pool slots" and "Vertex and
index buffers" below.

The retry in `build/spool_limits.py` uses these properties of Driver 1.04
(confirmed-static).

* FUN_008FC400 opens an in-memory CHNK using its offset table. The MACO
  reader (0x00BBAC20) selects MAHE and MARC by tag, and 0x00BBA220 selects
  MARH and MARP by tag (0x008FB340 and 0x008FB3A0). Neither uses the
  description after the payload. The six stock descriptions, from
  `Material Container` through `Render Method Parameter`, are identical
  across the sampled templates. Omit only exact tag/description pairs under
  MACO. Keep all other names, MATX data, resource IDs and bindings.
  `formats/upvh.py`, `game/car_render.py` and the package shader scanner
  in `build/dsfcar.py` also follow tags and payloads.
* The 52-byte MARP holds the parameter name in its first 32 bytes
  (hashed via 0x00BAA250), four values at +0x20..+0x2C and the type at
  +0x30. Accesses in 0x00BBA220 and 0x00BB9DB0 need only byte and dword
  alignment. Use 4-byte alignment for that layout. The CHNK writer also
  rounds the end of a described payload, so changes in label and alignment
  costs interact.
* `rebuild_drsp` emits one uint16 index buffer and single-stream triangle
  lists. In SBBH v4 (0x00BB9A60), material is at +8, vertex streams at
  +0x10/+0x18, base at +0x20, index buffer at +0x30 and first/count at
  +0x38/+0x3C. For each draw, replace only identical complete vertex rows
  by the same local index, in first-use order. Each corner still fetches
  the same bytes at `base + index[first + i]`, including skin, UVs, panel
  channels (s9) and crush targets (s12). DSF's vertex shader gets those
  attributes from the declaration. MODL resolves submodels by UID
  (0x006A58F0). No part, LOD, draw order, index count or dependency changes.
  Shared lens passes use the same rewritten range and base. Skip buffer
  rewriting on second streams, conflicting aliases, gaps, invalid ranges
  or unexpected buffer layouts.

Keep rejected entries private until the original fallback succeeds. A
fallback that triggers a rotor retry must still trigger it. Check the
fallback and every proposed replacement with `chassis_variants.fill` on
a disposable exterior. This accounts for the additional SBMCs, MODL, MDID,
VXDP, IXDP and padding. The normal final fill allocates the real UIDs once
in the original order. Try material packing first, then vertex packing
only if needed. Kind 0 and 1 keep their existing limits and data.

### Isolated measurements on 742db851 (#797)

The offline sample was deliberately biased toward previous failures. The
older 4a60ab2a reports supplied the order only. From the 721 jobs in the
two batch lists, 34 ordinary post-#797 conversions ran through the pool in
about 22 minutes including waits, with a capture at each rejected exterior
check. Eight paired builds added four distinct models. Eight more distinct
whole-cabin fits came from matching 742db851 car-store reports with the
default batch options. This establishes results for 46 models only.

Replay the rejected VEHCs with the variant parts from the corresponding
report via `chassis_variants.fill_entry`. Serialize and read the CHNK
again for each encoding. The savings below are sums of **rounded reads**
against the original 31 rejected whole cabins, including the 18 that
still fail. The two rejected rings are separate.

| Encoding | Whole cabins fitting | Total bytes saved | Rings fitting (of 2) |
| --- | ---: | ---: | ---: |
| Original | 0 | 0 | 0 |
| Stock descriptions removed | 6 | 1,462,272 | 2 |
| MARP alignment alone | 1 | 262,144 | 0 |
| Both | 10 | 2,297,856 | 2 |
| Both plus vertex packing on every entry | 13 | 4,005,888 | 2 |

The retry stops at the first fit. This projects 15 whole, 29 ring, 2 rear
to 28 whole, 18 ring, 0 rear in this sample. Across both round trips
(materials alone, then materials plus vertices), each of the 33 entries
retained its ordered indexed triangles, material bindings, part/LOD records,
declarations, dependencies and parameter names and payloads. Each comparison
covered 1,210 draws, 2,540,757 triangles including repeated passes and
76,706 MARPs. Each of the 15 recovered models also rendered identically
before and after packing at the same detail in a 600 x 320 front three-quarter
`car_render` view. All 15 changed when compared with the old fallback.
No engine limit was lifted.

In paired `port_batch build --gui --packages` archives, AH_3000_65,
ALF_GTV6_86 and AMC_JavelinAMX_71 recovered whole cabins. CHR_JeepGCSRT8_09
and NIS_GTR_12 went from rear half to ring. AST_VantageV600_98, MER_S65AMG_12
and BMW_M3E30_91 were byte-identical controls. All 16 packages passed the
package reader. All VEHC payloads matched their worker chunk and merged
archive. The only rendered changes were cabin and added regions on the five
improved cars.

* Austin-Healey host 129 adds 28 extra exterior submodels in part 1.
  The whole cabin read 0x289000, 0x27D000 without descriptions, 0x287000
  with alignment alone, 0x276000 with both. The unfilled 0x287000 original
  would have understated the final cost.
* Alfa Romeo GTV6 needed all three steps. The original whole cabin read
  0x298000, both material changes took it to 0x287000, and the final read
  was 0x27E000.
* In a separate GT-R run with `--mdxn-limit 0x26F000`, both versions retried
  with plain brake rotors. Packed ring MDXN 0x26E800, read 0x272000, up
  from an LOD-1 cabin. Kind 0 and 1 matched byte for byte in this run and
  in all eight normal pairs.

**Runtime check.** `tools/wsb/run-series.ps1 -Vm -VmId 1 -SpoolTrace` runs
the existing read-only `dump-spool-limits.ps1` alongside the guest memory
sampler and writes `spool.log`. In vm1-20261219-215213 (before) and
vm1-20261219-215508 (after), the 2 GiB Driver 1.04 executable loaded the
Austin-Healey, GTV6, Jeep, GT-R and BMW M3 E30 in succession, including
chase, overhead and cockpit views. Both logged replay recording and
finished. Peak private memory was 1,139 MiB in each run, peak virtual
1,341 and 1,340 MiB respectively. In both runs the busiest sampled pool
11 slot peaked at 91,536 bytes and 305 nodes. The 5-second samples saw
no heap read buffer. Sampling cannot rule out a shorter allocation.

In vm1-20261219-221258, the package reader registered all eight `car.sp`
files alongside the vanilla archive. Cycling through the five improved
cars three times with traffic and visual damage gave 15 successful player
swaps and 15 successful damage calls. All 40 logged asynchronous reads
matched the package offsets and the predicted rounded sizes. The 17
exterior reads were 0x276000 (Austin-Healey, three times), 0x27E000
(Alfa, four), 0x276000 (AMC, three), 0x275000 (Jeep, three) and 0x274000
(GT-R, four). Pool 11 peaked at 88,560 bytes and 289 nodes per slot in
the samples. None showed a heap read buffer. Over 356 seconds, Driver
private memory reached 1,169 MiB and finished at 1,161 MiB. Peak virtual
memory was 1,389 MiB. This checks repeated loads over a few minutes only.

### Separate trim compatibility check

HEN_VenomGT_12, ID 3 on host 225, had a whole cabin on 742db851 (VEHC
0x27E000, read 0x27F000). An independent trim prototype produced a larger
whole cabin and selected the ring (read 0x24C000). This case is outside
the sample above. The final trim capture after restoring cockpit UVs had
the same fallback bytes as the corresponding ship build (SHA-256
`dbba5e60e0ab66db7a939ac3c1d75cd368cc54135bbd6903caa5b25571a31863`).
For the rejected kind-2 capture, SHA-256
`9ee489d82457010760121cb39d779d426c36ab7c3ff9d46bee35e24cf508846d`,
the read was 0x29B000 originally, 0x28C000 without descriptions, 0x298000
with alignment alone, 0x284000 with both and 0x27B000 with vertex packing.
The final MDXN was 0x277800 and the read had 20 KiB to spare. Host 225 has
no extra chassis parts. All 45 draws, 72,963 expanded triangles and 2,888
parameters matched the same-detail original, as did the 800 x 450 render.
The paired fallback supplied the unchanged kind 0 and 1 data.

### Integrated build on 984350fd (#798)

Eight targeted `port_batch build --gui --packages` pairs used the merged
trim and paint code. The following are the four changed cars. All columns
give rounded **reads** after chassis variants. The rejected column measures
the recovered detail before either packing step.

| Car | Cabin before → after | Before | Rejected | Material packing | Final |
| --- | --- | ---: | ---: | ---: | ---: |
| HEN_VenomGT_12 | ring → whole | 0x24C000 | 0x29B000 | 0x284000 | 0x27B000 |
| BMW_M3E30_91 | ring → whole | 0x24D000 | 0x28C000 | 0x272000 | 0x272000 |
| CHR_JeepGCSRT8_09 | LOD 1 → ring | 0x19C000 | 0x29F000 | 0x289000 | 0x26D000 |
| NIS_GTR_12 | LOD 1 → ring | 0x18E000 | 0x29B000 | 0x283000 | 0x279000 |

The rejected Venom matched the single-entry capture above byte for byte.
The BMW added 35 submodels in part 1, growing the rejected read from
0x28A000 to 0x28C000. The GT-R retried plain rotors in both builds. With
an explicit 0x26F000 MDXN limit it recovered only the rear half, MDXN
0x26C000 and read 0x270000. All comparisons kept kinds 0 and 1 identical.
The four controls kept every VEHC byte, including AH_3000_65 (29 extra
exterior submodels), ALF_GTV6_86 and AST_VantageV600_98 on the ring, and
NIS_370Z_10 on the whole cabin (read 0x275000).

The worker, merged archive and package VEHCs agreed across all 16 packages.
Replaying the four changes at equal detail gave identical indexed corners,
draw order, materials, part tables and dependencies across 204 draws,
324,802 triangles and 11,890 MARPs. The workers recording these comparisons
produced the same final chunks as the ordinary build. `render_compare`
found only cabin and added regions on the four improved cars.

The same worker path rechecked the remaining 11 improvements predicted
on 742db851. For these, the comparison used the fallback already built
in each conversion. All 11 reached the ring before packing. Five recovered
the whole cabin, AMC_JavelinAMX_71, BMW_M5E28_88, BMW_M5_95, BMW_Z4_11 and
BUI_GSX_70. The E28 read exactly 0x280000. AUD_RS3_11, BMW_M5E39_03,
BMW_M5_09, BMW_M6Design_10, BMW_M6_10 and BMW_M6_13 stayed on the ring.
Three more workers covered the other large exteriors from #578.
AUD_2_SportQuattro_86 and FOR_CountrySquire_66 kept the ring. MER_S65AMG_12
recovered the ring from its rear half (0x291000 rejected, 0x279000 packed).

Across the 22 targeted cars this gives 1 whole, 18 ring, 1 rear half and
2 LOD 1 before and 8 whole, 14 ring after. The sample favours known size
problems and does not estimate the full roster. The ten improvements
together matched at equal detail across 479 draws, 865,681 indexed
triangles and 27,376 MARPs. All ten 600 x 320 same-detail renders were
pixel-identical. Each differed from the original fallback.

In VM1 runs vm1-20261219-231233 and vm1-20261219-231543, both merged
archives loaded Venom, M3 E30, Jeep, GT-R and 370Z, including overhead,
chase and cockpit views. Peak private memory was 1,140 and 1,145 MiB
respectively, peak virtual memory 1,368 and 1,358 MiB. The busiest sampled
pool 11 slot peaked at 110,864 bytes and 380 nodes in both runs. None of
the 52 samples showed a heap buffer.

In package run vm1-20261219-231859 the first four cars cycled twice with
traffic, with eight successful player swaps and eight visual damage calls.
All 25 asynchronous reads matched the expected offsets and lengths. Ten
were exterior reads, including a 0x27B000 Venom read during Film Director
playback. Peak private and virtual memory were 1,162 and 1,486 MiB.
Pool 11 peaked at 110,864 bytes and 380 nodes. None of 53 samples showed
a heap read buffer.

Film Director entered playback and advanced to 00:31 of a 01:27 clip.
The footage showed a spinner over a nearly stationary scene from 00:15.
The same scripted swaps, damage and pauses on the original fallback
packages (vm1-20261219-232511, 32 reads matched) also showed a spinner,
at 00:37. The vanilla host cars on the vanilla archive without dsfcars.asi
(vm1-20261219-233058) reproduced it at 00:16 and 00:28. This limits what
these runs establish about continuous replay. With no pauses or damage
(vm1-20261219-233658), Film Director reloaded Venom and reached 00:46
of 00:58 with the spinner still visible. All 17 reads matched. The
probe did not verify playback through every swap or to the end.

## Entries per CHNK: 1100 (confirmed-static)

The chunk reader (constructor FUN_008FBE30, about 0x5618 bytes) holds the
entry table inline: 16-byte records at +0x08, count at +0x44C8, a pointer
vector at +0x44CC with its count at +0x55FC. FUN_008FC400 (in-memory CHNK)
and FUN_008FC2F0 copy `count` records with no bound check, so a CHNK with
more than (0x44C8 - 8) / 0x10 = 1100 entries overwrites the reader's own
fields. Most MDXN parsers put this reader on the stack (FUN_00BBAFE0 VXCK,
FUN_00BBB510 SBMC, ...).

What it limits:

- **Root of dngvehicles.sp**: 1100 entries, so at most 1097 VEHC, which is
  365 vehicles (vanilla 150; the room is 215 more).
- **One DRSP**: 1100 children (TEXC + MACO + SBMC + VXCK + IXCK + MDID).
  Vanilla maximum is 382 (VEHC 144), e5-big has 415. A converted car with
  more than about 1090 submodels has to split its resources across several
  DRSPs: MdxnResource_PollDelayedRelease (0x00BB93F0) states 8 and 9 process
  every DRSP child of the MDXN in turn, as SSIC's five DRSPs show.
  Cross-DRSP UID references are resolved through the global hash tables,
  so that should work, but it is untested.

`dsfcars.asi`'s `archive` module lifts the limit for every reader; see the
next section.

## Raising the root entry limit

`dsfcars.asi` module `archive` (`tools/asi/src/mod_archive.cpp`) lets a
CHNK hold up to `[archive] max_entries` entries (default 16384) and lets
archives grow past 2 GiB. With it, `dngvehicles.sp` holds a car for every
free base model ID: 849 added cars (IDs 1..999 minus the 150 vanilla ones;
`port_batch.py --id-policy asi` assigns all of them, the default policy
1..61 and 304..999, so 757). In game, a 2,724-entry archive
(757 clones, 2.67 GB) loads, and cars from both ends of the root table spool,
spawn and drive (confirmed-runtime, runs below). Static analysis:
`tools/ghidra/ArchiveExplore.java` (one-pass `call:`/`scalar:` scan),
outputs in `out/ghidra/archive1..9`.

### The reader (confirmed-static)

Constructor FUN_008FBE30, vtable 0x00E3AF64 (one slot, the deleting
destructor FUN_008FC730), 0x5618 bytes:

| Offset | Field |
| --- | --- |
| +0x04 | mode: 0 in memory, 1 file, 3 nested in a parent entry |
| +0x08 | entries: fixed vector of 1100 × 16 bytes `{tag, offset, u8 version, u8 name_len, u8 align_log2, u8 flag, size}` |
| +0x44C8 | entry count |
| +0x44CC | payload pointers: fixed vector of 1100 |
| +0x55FC | pointer count |
| +0x5600 | file handle (index into the file layer's 32 slots) |
| +0x5604, +0x5608 | parent reader, entry index in the parent (mode 3) |
| +0x560C | open children of this reader |
| +0x5610 | async open state; +0x5615 success |

The object can't grow: it is embedded (spool object +0x14,
ShiftGridResourceMap keeps a field at +0x5618 right behind its reader) and
34 functions put one on the stack (`MOV EAX,0x5618; CALL __alloca_probe`).
The async open also reads the entry table through one static buffer, a byte
vector of 0x4800 bytes at 0x01455FC4 (size at 0x0145A7C4, current user at
0x01455FC0), so a file-backed CHNK of more than 1151 entries overflows that
too.

Who touches the table: a scan for 0x44C8, 0x44CC, 0x55FC, 0x44C0, 0x1130,
0x5600..0x5615 and the static buffer finds only the reader's own functions
(0x008FB200..0x008FCA00), plus FUN_00496FF0 reading +0x5615. Everything else
calls the accessors (FUN_008FB3A0 pointer(i) from 97 sites, FUN_008FB340
tag(i) 45, FUN_008FB370 version(i) 31, FUN_008FB3C0 size(i) 14, FUN_008FB720
read size(i) 14, FUN_008FBE90 read(i) 10). None of them is inlined anywhere,
so the exe was built without whole-program optimisation, and replacing them
with standard thiscall functions is safe.

### The patch

Entries 0..1099 stay inline. A reader whose CHNK has more entries gets a
side table for entries and pointers 1100 and up, keyed by the reader's
address (64 slots, SRW lock). Every reader function that indexes the table
or walks it is replaced by a C++ copy that uses the side table for indices
of 1100 and up. For a reader of up to 1100 entries each copy does what the
vanilla function did (same calls, same order). Fourteen entry-point jumps,
applied only if all fourteen sites hold the vanilla bytes:

| VA | Vanilla function | Original bytes (checked) | New |
| --- | --- | --- | --- |
| 0x008FB340 | tag(i) | `8B 44 24 04 C1 E0 04 8B 44 08 08 C2 04 00` | `E9` → `h_tag` |
| 0x008FB370 | version(i) | `8B 44 24 04 40 C1 E0 04 8A 04 08 C2 04 00` | `E9` → `h_version` |
| 0x008FB3A0 | pointer(i) | `8B 44 24 04 8B 84 81 CC 44 00 00 C2 04 00` | `E9` → `h_ptr` |
| 0x008FB3C0 | size(i) | `8B 44 24 04 C1 E0 04 8B 44 08 14 C2 04 00` | `E9` → `h_size` |
| 0x008FB570 | set size, flag and alignment of i | `56 8B 74 24 14 57 8B 7C 24 0C` | `E9` → `h_set_entry` |
| 0x008FB5E0 | seek (mode 3 adds the parent entry's offset) | `8B 54 24 04 8B 41 04 83 E8 01` | `E9` → `h_seek` |
| 0x008FB620 | close (also reached from 0x008FB9D0 and the destructor 0x008FBE80); frees owned payloads | `56 8B F1 8B 46 04 83 F8 03` | `E9` → `h_close`, which also frees the side table |
| 0x008FB6F0 | aligned size(i) | `8B 44 24 04 C1 E0 04 03 C1` | `E9` → `h_aligned_size` |
| 0x008FB720 | read size(i, align) | `56 8B 74 24 0C 57 8B F9` | `E9` → `h_read_size` |
| 0x008FB770 | name(i) | `53 56 57 8B 7C 24 10 8B F1` | `E9` → `h_name` |
| 0x008FB880 | attach a payload to i | `53 55 8B 6C 24 18 56 57` | `E9` → `h_set_data` |
| 0x008FBE90 | read entry i | `53 55 56 57 8B F9 E8 85 B7 F5 FF` | `E9` → `h_read_entry` |
| 0x008FC0A0 | async open state machine | `83 EC 1C 53 56 8B F1 8B 86 10 56 00 00` | `E9` → `h_poll`; a table of more than 1100 entries is read into a heap buffer instead of the static one |
| 0x008FC400 | open a CHNK in memory | `83 EC 18 53 8B 5C 24 20 81 3B 43 48 4E 4B` | `E9` → `h_load_mem` |

Each jump replaces the first five bytes; the rest of the vanilla function is
never reached. Not replaced: FUN_008FB500, FUN_008FB940, FUN_008FB9E0,
FUN_008FBB30, FUN_008FBBD0 (write a CHNK to disk), FUN_008FBF30 and
FUN_008FC2F0 (append). No call, jump or data reference reaches them.

A count above `max_entries` is treated as a bad header (the open fails)
instead of corrupting memory. Cost: nothing for readers of up to 1100
entries. For `dngvehicles.sp` the side table holds the entries past 1100
(1,624 in the test, 26 KB), and each access to one of them takes a shared
lock.

### File positions past 2 GiB (confirmed-runtime)

The first runs with the 2.67 GB archive (`20261022-215228`, `-215759`)
hung on the loading screen with the CPU busy. The plugin's log showed SSIC's
nested reader (FUN_005A0DE0 → FUN_008FC5C0) opening a CHNK of 2,724
entries, the root's own count: reads at or past 2 GiB came back from the
start of the file. FUN_0085A970, the file layer's seek, stores the position
and then does:

```text
0085A9AE  83 79 30 00     CMP dword ptr [ECX+0x30],0
0085A9B2  7D 07           JGE 0x0085A9BB
0085A9B4  C7 41 30 00...  MOV dword ptr [ECX+0x30],0
```

Everything after it is unsigned. FUN_0085AB80 keeps
`GetFileSizeEx().LowPart` rounded up to 2 KiB at +0x28. FUN_0085AD10 issues
`ReadFile` with `OVERLAPPED.Offset = pos & ~0x7FF` and `OffsetHigh = 0`
(no buffering, overlapped). FUN_0085AE50 advances +0x30 with unsigned
compares. The patch turns the `JGE` into `JMP` (0x0085A9B2: `7D` → `EB`,
checked against `83 79 30 00 7D 07`). A position past the end is still
clamped to the file size by the next check; that only differs from vanilla for
a relative seek to before the start of the file, which the readers never do.
The new limit comes from the u32 offsets in CHNK headers and the rounded size
at +0x28: just under 4 GiB (4 GiB - 2 KiB). `[archive] large_files=0`
leaves the seek alone.

Ported cars take about 3.45 MB each (`out/batch/first`: 31 cars,
107 MB; `out/testdrive`: 40 cars, 137 MB). Without this patch an archive
tops out at about 480 added cars. With it, all 849 free IDs fit (about
3.4 GB).

### Everything else that scales with the car count (static check)

| Structure | Limit | Matters? | Evidence |
| --- | --- | --- | --- |
| Base model IDs | below 1000. FUN_005A7FC0 (vehicle LOD spool request) sets interior = `(short)id + 1000` and exterior = `(short)id + 2000`, so a base ID of 1000 or more collides with another car's interior or exterior | yes for standalone archives. The [package plugin](roster-2k.md) rewrites the variant keys in memory for 2048 added cars | confirmed-static |
| SSLP record count, VEHC index in a record | u16 (SSLP +0x02; `{u16 id, u16 index, u16 kind}`) | no (65,535) | confirmed-static |
| VSCT record count | u16 at VSCT +0x06 | no | confirmed-static |
| SSIC size | measured at load (FUN_005A0DE0), so bigger SSLP and VSCT tables are fine (2,724 records: +76 KB) | no | confirmed-runtime |
| Spool object ID lists (+0x5B44, +0x5F50, +0x6368, +0x668C, +0x6998, +0x69A4, +0x6CB0, +0x6CBC, +0x6FC8, +0x6FD4) | inline node pools of 48 or 64 nodes, sorted by u16 ID (FUN_005A1660, FUN_005A17A0, FUN_005A1D00, FUN_005A2230) | no: they hold requested and resident IDs, bounded by the 35 + 2 + 2 slots, not by the archive | confirmed-static |
| Global UID list (16384), resource hash arena (45,000 nodes), MODL part index (85,000) | grow with resident resources | no | "Global lists" below |
| Garage list, maker groups, save flags | IDs 0..303, 40 groups, 304 slots (dsfcars.asi `[garage]`: 0..2200, 120 groups, flags of 304+ in a side file) | for the garage and save only | `batch.md`, `asi.md` (module `garage`) |
| Lua `vehicleStats` | a Lua table | no | |

A scan for 2000 (0x7D0) and 3000 (0xBB8) found no other code that derives a
model ID from another: FUN_00694720 and FUN_00695D90 compare camera values
with 2000, FUN_00506C90 is timing.

### In game (confirmed-runtime)

Test archive `out/lim-root-full.sp`: the vanilla archive plus 757 clones of
248 (Cobra), 293 (Buggy), 250 (Volt) and 266 (Desanne) in turn, at IDs
1..61 and 304..999 (2,724 root entries, 2.67 GB):

```sh
uv run dsff clone_vehicle out/vanilla/Install/dngvehicles.sp out/lim-root-full.sp \
    --source 248,293,250,266 --id 1-61,304-999 --root-limit 3003
```

ID 459 sits at root entries 1098..1100 (its exterior is the first
side-table entry), 460 at 1101..1103, 700 at 1821..1823, 999 at 2718..2720
and SSIC at 2721.

| Run | Archive, plugin | Result |
| --- | --- | --- |
| `20261022-215228`, `-215759` | test archive, `[archive]` without the seek patch | hangs on the loading screen (SSIC read from offset 0, above) |
| `20261022-220605` | test archive, `[archive]` only | 266, 1, 459, 460, 700 and 999 spool, spawn, take the player and switch to the cockpit |
| `20261022-220929` | test archive, whole plugin (`archive`, `garage`, `hud`) | 459, 460, 999 in cockpit view with the throttle held: 460 to 63 mph, 999 to 114 mph |
| `20261022-221412` | same | 62, 459, 700, 1: 459 to 73 mph, 700 to 46 mph, 1 to 49 mph |
| `20261022-221150` | vanilla archive, whole plugin | 266, 130, 303 as before (130 to 46 mph, 303 to 100 mph) |
| `20261022-221629` | test archive, no plugin (negative control) | never reaches the menu: `Driver.log` stops after the D3D9 hook, no Lua runs, and the process ends with code -1 after 10 minutes |

The first car of each run shows no speed, in the vanilla run too: the
harness's throttle hold starts before that car's cockpit view. The clones'
HUD names are wrong because they have no `vehicleStats` entries
(`in-game-tests.md`), which is unrelated.

### Tools

`--root-limit N` raises the 1100 check in `src/dsfforza/build/port_batch.py` (`plan`,
`build`, `remerge`), `src/dsfforza/build/port_car.py` and `src/dsfforza/build/clone_vehicle.py`. The
default stays 1100, so archives for an install without the plugin stay safe;
3003 covers every base ID below 1000. `clone_vehicle.py --id` takes a list
or ranges and `--source` a list to cycle through (the test archive above).
`upvh.py lint` has no root limit.

### Open

- Only the vehicle root was tested past 1100 entries. The same code serves
  every reader, so a DRSP with more than 1100 children should load too, but
  the graphics pool slot (about 1800 render objects, below) would run out
  soon after. Untested.
- An archive past 1100 entries or 2 GiB on a game without the plugin hangs or
  corrupts memory. `tools/install.ps1` refuses such an archive unless `-Asi`
  installs the plugin with it, and `dsff install --no-plugin` builds for at
  most the vanilla room.

`port_batch.py --id-policy asi` also uses the 92 free IDs inside 62..303
(after 1..61, before 304), hence 849 against the default policy's 757.

## Graphics pool slots (confirmed-static)

GraphicsManager_Construct (0x00BAD960) builds 21 pools from two `.data`
tables: names and slot counts at 0x00FD25D0 (8 bytes each), and
`{flag, SYS KiB, SYS nodes, GPU KiB, GPU nodes}` at 0x00FD2678 (20 bytes
each). It asserts `GPU KiB % slots == 0` (int3 otherwise) and calls
GraphicsPoolHeap_Initialize (0x00BB50D0, `ECX = 0x019B3BE0`), which splits
each pool evenly over its slots (FUN_00BB4BE0, sizes rounded down to 16):

| Pool | Name | Slots | SYS per slot | SYS nodes per slot | GPU per slot |
| ---: | --- | ---: | ---: | ---: | ---: |
| 8 | Vehicle Global | 1 | 3 MiB | 4096 | 1 KiB |
| 9 | Vehicle Spooled | 35 | 239,664 B (0x3A830) | 1872 | 1 KiB, 29 nodes |
| 10 | Vehicle Spooled Int | 2 | 4 MiB | 32768 | 1 KiB, 512 nodes |
| 11 | Vehicle Spooled Ext | 2 | 4 MiB | 32768 | 1 KiB, 512 nodes |

FUN_005A1520 picks the pool from the SSLP kind (0 → 9, 1 → 10, 2 → 11;
vehicle SSIC → 8), and the slot index is the handler's per-kind index
(FUN_00858860 stores it at model +0x564). FUN_00BB5690 selects the pool and
clamps the slot to `count - 1`.

What goes in a slot: ResourceObjectPool_Allocate (0x00BB5470) hands out the
small render objects the MDXN parser creates in SYS memory (memtype 0, align
0x10): 0x48 per vertex buffer, 0x40 per index buffer, 0x50 per submodel,
0x28 + 3 x 0x40 per texture, `0x30 + 0x1C n` per material plus 0x30 to 0xE0
blocks per render method, and the MDID list (8 bytes per UID). Nothing calls
it with memtype 1, so the GPU part is unused on PC. Each allocation also
takes about one range node (a trailing split). Vertex, index and texture
data don't go here (see the next section).

The calls, from the disassembly (confirmed-static; the slot state in the
#540 dumps confirms it at runtime). ResourceObjectPool_Allocate's `this` is
the pool owner `{u32 pool, u32 slot, u32 memtype, ...}`; the slot's range
allocator is `[owner + 0xC + pool * 0x5C] + slot * 0x60 + memtype * 0x2C`, and
ResourceIndexAllocator_Allocate (0x00BB5290) gets `(size, align, pool, slot,
memtype)` on the stack (it reuses the second slot for the range end).
Allocator fields: +0x04/+0x08 node capacity, +0x0C free-node head, +0x10
offsets, +0x14 nodes used, +0x18 bytes, +0x1C bytes used, +0x28 nodes (16
bytes each). FUN_00BB4750 finds a free range big enough; ResourceIndexPool_Acquire
(0x00BB47D0) then pops a node for the split with no check, so a slot that
still has bytes but no free node reads address 0 at 0x00BB47EC. There `EBX`
is the free range's node index and `ESI`/`EDI` its neighbours' indices, not
a pool or kind: read the pool and slot from the allocator's arguments at
`[ESP+0x38]` and `[ESP+0x3C]` (the frame below the return address 0x00BB54EB).

The other pools of the same tables, for reference (slots, SYS KiB, SYS
nodes): 17 "GUI Image small" 16, 0x10, 0x80; 18 "GUI Image medium" 2, 0x10,
0x80; 19 "GUI Image large" 10, 0x10, 0x80; 13 "Character Spooled" 4, 0x100,
0x80. Pool 19 holds gui.sp's kind-0 items (the garage pictures): 12 nodes a
slot, so at most 4 textures (`gui-assets.md`, "Shared SPOIs crash the
garage"; issue #540, the garage crash of the v0.2.0 install).

From those sizes the Desanne uses about 31 KB and 300 nodes of its slot,
and e5-big about 50 KB and 450 nodes (estimates). The node count runs out
first, at roughly 1800 render objects per kind-0 car. ResourceIndexAllocator
returns 0 when it can't fit an allocation, and the MDXN parsers dereference
the result without a check, so exhaustion crashes.

**Raise by code** (only if converted cars approach 1800 objects;
`tools/game/dump-spool-limits.ps1` shows the real usage). The table is in
`.data`, which is already writable, and the game reads it once at startup.
Write it from DllMain, not from a thread, so it lands before
GraphicsManager_Construct runs:

| VA (RVA) | Vanilla | Meaning | Proposed |
| --- | --- | --- | --- |
| 0x00FD2730 (0x00BD2730) | `00 20 00 00` | Vehicle Spooled SYS KiB, all 35 slots | 0x4000 (468 KiB per slot, +8 MiB total) |
| 0x00FD2734 (0x00BD2734) | `00 00 01 00` | Vehicle Spooled SYS nodes | 0x20000 (3744 per slot; the node array is malloc'd, 16 B each) |

Keep GPU KiB (0x00FD2738, 0x23) a multiple of the slot count. The parent
arena (GraphicsParentArena_Initialize) is sized from the sum of all SYS
fields, so it grows by itself.

## Draw queue: 16384 entries per frame (confirmed-static)

Not a spool limit, but the one a ported car first ran into: on 2026-10-28
the game ended with no error when the user picked the Hennessey Venom GT
(420) in a garage. `Driver.log` ends at `spawnVehicle( HUNTERS POINT, 420,
nil)`; the Windows event log has `Exception code: 0x80000003, Fault offset:
0x007B5B5A` (VA 0x00BB5B5A). Outputs: `out/ghidra/venom1..3`.

0x00BB5B5A is the `INT3` at the end of FUN_00BB5A50, just past the graphics
pool code above. FUN_00BB5A50 queues one draw (callers:
ShiftDrawMetadata_Enqueue 0x006BA880 and FUN_00BB42E0):

```text
00BB5A88  8B 44 24 48        MOV EAX,[ESP+0x48]   ; the queue
00BB5A8C  8B 08              MOV ECX,[EAX]        ; count
00BB5A92  3B 48 04           CMP ECX,[EAX+4]      ; capacity
00BB5A95  0F 84 BF 00 00 00  JZ 0x00BB5B5A        ; INT3
...
00BB5B4C  E8 BF FB FF FF     CALL 0x00BB5710      ; append
```

The queues: RenderQueueHolder_Construct (0x00BB6580) allocates one
0x130158-byte manager (holder 0x019B6434) and RenderQueueManager_Construct
(0x00BB5960) embeds two queues in it, used in turn (FUN_00BB5780 flips them,
FUN_00BB5800 zeroes the active count). A queue is `{u32 count, u32 capacity
= 0x4000, block, entries}`, the entries 0x20 bytes each (0x80000 per queue);
the block is a separate 0x18000-byte constants area plus 0x80 flags
(FUN_00BB84E0), not per entry. FUN_00BB5710 appends with a compare-exchange
on the count and no bound. Its other checked caller, FUN_00BB5B70, skips the
draw when the queue is full; FUN_00BB5A50 traps. A third caller has no
check at all: ShiftRenderCache_FinalizeEntry (0x00BB6DA0) replays a cached
draw list into the active queue (`[0x019B6434]+4`, the call at 0x00BB7301).
Once that replay pushes the count past 16384, the two equality checks never
fire again and every append writes past the array. Queue B's header
(+0x980B0) directly follows queue A's entries, so entry 16384 of queue A
overwrites it, and a later frame finds a queue whose count equals its
capacity (the trap above) or whose entries pointer is 0. The user's second
crash that day is that: `Driver_20261028_200039.dmp`, access violation
writing address 0 at 0x00BB5737 (FUN_00BB5710's first store, EDX =
index x 0x20 + entries = 0), called from FUN_00BB5A50. The equality checks
also race: two threads that both read 16383 append 16384 and 16385. (The
cache's own queues, the call at 0x00BB6FC3, take a size class from
0x00FD2824 at least as big as the list, so they can't overflow.) A fourth append
into the frame's queue is inlined in the job-side draw path at 0x006C21F0, with
its own compare-exchange; it stops at the limit (`cmp esi,0x4000; jae` at
0x006C21F9), so it can't overrun. RenderQueue_FilterAndConsume
(0x00BAAEA0) hands `[entries, entries + count)` to RenderQueue_FilterRange
(0x00BBC0C0), which filters it in packets into a fixed global output area
(0x019C66C0, about 3.5 MB); that is why the capacity isn't simply raised here.

Each queued draw also takes draw data from one of two 4 MB per-frame arenas
(`mov ebx,0x400000` at 0x00BAEF1D, renderer init FUN_00BAEF10). The engine's
own bump (FUN_00BAEF80) fails when the arena is full; the job-side bump
FUN_00BB78A0, 64 bytes and more per draw, has no check. DSF Enhanced's PR #12
measured frames of 13,000 to 15,000 draws (3440x1440, wide FOV) that ran past
an arena and crashed at 0x00C2A59A / 0x00C389A2 before the queue was full (its
run `vm2-20261029-010751`; not rerun here). So a heavy frame can end the game
below 16384 draws, where the queue's bound doesn't help.

So the limit is 16384 queued draws per frame for everything on screen and in
the passes that render it, not a per-car budget. One car's share is one
draw per submodel of its current LOD per pass. Offline survey of the root
VEHCs (`full_lod_subs` of `dsff vehicle_limits`: submodels in the mask-4 LOD
of the full entry, the one `VehicleFullDetail=1` draws at any distance):

| Cars | Median | p90 | Max |
| --- | ---: | ---: | ---: |
| vanilla (150) | 97 | 113 | 129 |
| ported, v0.1.2 (`out/master`, 573) | 60 | 72 | 88 |
| ported, master 3ca28fd (`out/build`, 573) | 76 | 93 | 121 |

The Venom: 59 → 84 in the full entry, 10 → 19 in the exterior entry, 8 in
the interior. The submodels added since v0.1.2 (gloss and lamp materials
split out of shared subsections, #164 to #178) raised every ported car, but
none past the vanilla maximum: no single car is near the limit.

And ported cars barely reach a frame: traffic is vanilla models. In run
`vm2-20261028-234914` the plugin's census (`register.lua`) counted 79
traffic cars with every ported ID at 0, and 10 interesting-vehicle slots.
The ported share of a frame is the player's car: for the Venom 59 + 10 + 8
= 77 submodels (full, exterior, interior entries) in v0.1.2 against
84 + 19 + 8 = 111 now, per pass.

What filled the user's queue is the world. On 2026-10-28 at 10:06,
before the master build was installed (22:08), dsf_enhanced's worldlod
replaced `Install\san_francisco.dngc` (532 MB to 775 MB). The VM, with the
same dsf_enhanced and ini at 16:9: the vanilla world never queued 8192 draws
in a frame; worldlod's queued 11,264 as soon as the world was up, before any
probe car spawned (runs below). The user's 21:9 view and terrain LOD x0.25
draw more again.

**Patch:** `dsfcars.asi` `[render]` (`asi.md`, "Draw queue") makes the
three unchecked or trapping appends bounded and removes the trap, so a frame
past 16384 draws loses its last draws instead of ending the game. It does
nothing for the draw-data arenas. DSF Enhanced's `[Limits] DrawQueueEntries`
(dsf-enhanced PR #12, open on 2026-10-29) raises the queues and the arenas and
bounds the arena bump; `[render]` stands down when DSF Enhanced's guard is in
(#194). What is left is issue #185.

**In game (VM, master 3ca28fd's full build, the user's dsf_enhanced.asi and
unmodified ini).** Neither crash reproduced: the probe spawns cars on a
street, not out of the Hunters Point garage, and the VM's window is 16:9.

| Run | Plugin | Result |
| --- | --- | --- |
| `vm1-20261028-230138` | the installed one (no `render`) | 420, 488, 296, 11, 540 spawn, drive, cockpit and chase views; then a breakpoint at 0x005A759B from the harness's `-TrafficIds` (`in-game-tests.md`, "Traffic"), not the draw queue |
| `vm2-20261028-230155` | with `render` | same cars, same harness trap; `render` logged no drop and no frame at 12288 |
| `vm1-20261028-230723` | with `render`, high-water lines from 8192, no `-TrafficIds`, 8 s throttle in each cockpit view | finished, no crash; no frame reached 8192 queued draws with up to 377 traffic vehicles |
| `vm1-20261028-234848` | installed (no `render`), worldlod's `san_francisco.dngc` | finished, no crash; the probe stayed in zap mode and drove no car (worldlod's world loads slowly in the VM) |
| `vm2-20261028-234914` | with `render` (all three call sites), worldlod's world | finished, no crash; a frame reached 11,264 queued draws at world load; the Venom spawned and was driven |

With the vanilla world a VM frame stays under half the queue; with
worldlod's it passes two thirds at 16:9. With the plugin, `dsfcars.log`
says when a frame gets past 8192 and when draws are dropped.

## Vertex and index buffers (confirmed-static)

FUN_00BBAFE0 (VXCK) and FUN_00BBAD40 (IXCK) create D3D9 buffers through
FUN_00BB17A0 and FUN_00BB18F0: `CreateVertexBuffer(count * stride)` and
`CreateIndexBuffer(count * 2)`, managed pool, data memcpy'd in. The sizes
come straight from VXHD and IXHD, so there is no fixed vertex or index cap.
IXCK always passes format 0 (`D3DFMT_INDEX16`) whatever IXHD says, so a
submodel can reach at most 65536 vertices from its `base_vertex`. A
"dynamic" variant with a CPU copy exists (usage 0x208) but the MDXN path
never sets it, and I found no per-vehicle CPU copy of vertices (no damage
deformation buffer on this path). If a vertex declaration needs conversion,
FUN_00BAEF80 takes scratch from an arena and falls back to the raw data when
it is full, so that is not a limit either.

Vanilla maxima for reference (`src/dsfforza/game/vehicle_limits.py`): kind 0 has at most
3 VBs, 15,506 vertices in one buffer, 20,905 per car, 216,228 indices, 374
submodels, 13 submodels per part LOD; kind 1 reaches 21,446 vertices in one
buffer.

## Global lists

**Deferred resource-reference list, 16,384 entries (confirmed-static; NOT
write-only).** Earlier notes mistook `0x0185A6B8` / `0x0186A6B8` / `0x0188A6B8`
for a write-only UID list because nothing references those absolute addresses as
readers. In fact they are fields of `ResourceManager` (`0x01732BF0`):
`+0x127AC8` (`0x0185A6B8`, 16,384 handle-slot pointers), `+0x137AC8`
(`0x0186A6B8`, 16,384 `u64` UIDs) and `+0x157AC8` (`0x0188A6B8`, pending count).
The six writers (`0x006A5963`, `0x006A5A3D`, `0x006CC68A`, `0x00BAA05C`,
`0x00BAA2EE`, `0x00BAA365`) append unresolved handle slots without a bounds
check, and **every frame** `FUN_00699250` (`0x00699267`) calls `FUN_00BAE790`
(`ECX = 0x01732BF0`), which looks up each pending UID, binds resolved handles,
and swap-removes them by decrementing `[0x0188A6B8]` (`0x00BAE8CD..0x00BAE8FD`).
`FUN_004A20C0` (`0x004A2153`) zeroes the counter on loading-screen resets.
**Never NOP the six increments**: that breaks deferred material/submodel/texture
binding. On vanilla `san_francisco.dngc` with 60 vehicle slots and 721 Forza
packages, the counter stays well below 16,384 (peak 1,782 vanilla, 1,316 with
721 packages; runtime table below).

**Pending-submodel hash table, 15,000 inline nodes (confirmed-static and
confirmed-runtime; issue #542).** `GraphicsManager_Construct` (`0x00BADCD7`)
allocates a `0x66928`-byte `SubmodelMgr` (`FUN_00BBB7D0`, stored in
`[0x019BBA74]`, freed at `0x00BACD1F`). Offset `+0x30` embeds a chained hash
table (`SubmodelHash`, size `0x668E8`) holding submodels between `SBMC` parse
(DRSP pass 3 of the 7-pass table at `0x00FD285C`: `TEXC`, `GPCH`, `MACO`,
`SBMC`, `VXCK`, `IXCK`, `MDID`) and `VXCK`/`IXCK` finalisation (`FUN_00BBAB50`,
which registers the submodel in `ResourceManager` under `_SML` and removes it
from `SubmodelHash` via `FUN_00BBBCA0`):

| Offset from `[0x019BBA74] + 0x30` | Field |
| --- | --- |
| `+0x00` | `head`: LIFO free-list head when `free_count > 0`, else bump cursor (initialised to `+0x10`) |
| `+0x04` | `free_count` |
| `+0x08` | `live_count` |
| `+0x10 .. +0x57E4F` | `nodes[15000]` (`0x3A98` × 24-byte `{next, global_next, uid_lo, uid_hi, value, pad}`) |
| `+0x57E50 .. +0x668E3` | `buckets[0x3AA5]` (15,013 bucket heads; hash `(uid_hi ^ uid_lo) % 0x3AA5`) |
| `+0x668E4` | `global_head` (singly-linked list through `[node + 4]`) |

`SubmodelHash_FindOrInsert` (`0x00BBBE40`) is the only inserter; it allocates
nodes through a single call to `Pool24_Alloc` (`0x008CCAA0`) at `0x00BBBE9B`
(`E8 00 0C D1 FF`). `Pool24_Alloc` has no capacity check: once 15,000 submodels
are pending at once, the bump cursor crosses `+0x57E50` and writes 24-byte nodes
over the bucket head pointers. Both crash dumps in issue #542
(`Driver_20261030_072242.dmp` and `Driver_20261105_065653.dmp`, loaded with
`worldlod`'s `san_francisco.dngc` and without `dsf_enhanced.asi`) hit this
deterministically at `live_count = 0x3B29` (15,145) during `SceneModelType1`
(`0x00858370`) loading `GEGR -> MDXN`: vanilla `san_francisco.dngc` has 7,564
`SBMC`s in `GEGR` (`DRSP[12..19]`), while `worldlod` has 21,988 (`DRSP[12..19]`
and `DRSP[34..47]`), leaving 1,097 vanilla + 14,048 worldlod = 15,145 live
pending submodels at `DRSP[46]` entry 880. Node #15,010 (`DRSP[46]` entry 745,
UID `0x2D574C44_03EC12F0`) landed at `+0x57E50 + 10 * 0x18`, writing
`0x03EC12F0` into bucket `#0x3E` (`+0x57E50 + 0xF8`, `esi = 0x17AB7FC0`) and
the uninitialized 4th stack dword `0x00BBB6AF` (the return address of
`CALL 0x00BAA300` at `0x00BBB6AA`) into `+0x14`. Exactly 135 entries later,
`DRSP[46]` entry 880 (`0x2D574C44_03F61280`) hashed to bucket `#0x3E`, read
`0x03EC12F0` as a node pointer, and faulted at `0x00BBBE70` reading
`[0x03EC12F0 + 8] = 0x03EC12F8`.

Every accessor (`0x00BBBE40`, `0x00BBBD50`, `0x00BBBCA0`, and the inlined
lookups at `0x00BBAF4A`, `0x00BBB200`, `0x00BBB398`) follows node pointers only,
and `0x00BBBCA0` pushes freed nodes back onto `[this + 0]`. `dsfcars.asi`
`[render] submodel_table=1` (`tools/asi/src/mod_render.cpp`) replaces the call
at `0x00BBBE9B` with an allocator that keeps the 15,000 inline nodes and free
list untouched, parks `head` at `+0x57E50` when full, and serves nodes past
15,000 from lazy 4,096-node (96 KiB) overflow slabs whose removed nodes recycle
through `0x00BBBCA0`. When `dsf_enhanced.asi` (`SubmodelTableExtraNodes`)
already patched `0x00BBBE9B`, `dsfcars.asi` detects the non-vanilla bytes and
stands down.

* **Offline verification** (`tools/asi/build.ps1 -Test`): calls `Driver.exe`'s
  real `0x00BBB7D0`, `0x00BBBE40`, `0x00BBBD50` and `0x00BBBCA0` for 16,000
  entries (including `0x2D574C44_03EC12F0` at #15,010 and `0x2D574C44_03F61280`
  at #15,145): `head` stays parked at `+0x57E50`, all 16,000 look up and remove
  cleanly, and re-inserting 16,000 new UIDs reuses all 16,000 recycled nodes
  with zero extra slab allocations.
* **Confirmed-runtime (VM1, 2026-12-21):**
  - `vm1-20261221-073908` (standalone `dsfcars.asi`, no `dsf_enhanced.asi`,
    vanilla archive, traffic on, cars 266/248/250, `-SpoolTrace`): `0x00BBBE9B`
    hook active; `spool.log` recorded `submodel table live 0 / 15000 free 7564`
    after `GEGR` (matching the 7,564 vanilla `GEGR` SBMCs exactly), recycling
    those nodes across all subsequent vehicle spools, `deferred refs 0 / 16384`,
    zero crashes.
  - `vm1-20261221-074217` (with host `dsf_enhanced.asi` + `dsfcars.asi`,
    same probe): `dsfcars.asi` detected `0x00BBBE9B` already patched and stood
    down cleanly; same `free 7564` / `deferred refs 0`, zero crashes.

**Resource hash arena, 45,000 inline nodes (confirmed-static and
confirmed-runtime; issue #678).** `ResourceManager` is a single static `.bss`
object at `0x01732BF0` (size `0x27E098`, `0x01732BF0..0x019B0C87`), constructed
once at CRT startup (`0x00DC3F55` -> `0x00BAE930` -> `0x00BAEE50`) with a no-op
`atexit` stub (`0x00DC7F30`: `ret`). Its embedded chained hash table occupies
`+0x000000..+0x127AC7`:

| Offset from `0x01732BF0` | VA | Size | Field |
| --- | --- | --- | --- |
| `+0x000000 .. +0x01FFFF` | `0x01732BF0` | `0x020000` | `buckets[0x8000]` (32,768 bucket heads; hash `((u ^ (u >> 16)) & 0x7FFF)` where `u = uid_hi ^ uid_lo`) |
| `+0x020000 .. +0x127ABF` | `0x01752BF0` | `0x107AC0` | `nodes[45000]` (`0xAFC8` × 24-byte `{uid_lo, uid_hi, next, handle_slot, resource_type, ref_list_head}`) |
| `+0x127AC0` | `0x0185A6B0` | `0x000004` | `free_head`: LIFO free list linked via `node->next` (`+0x08`), initialised to `nullptr` |
| `+0x127AC4` | `0x0185A6B4` | `0x000004` | `bump_cursor`: initialised to `0x01752BF0` (`+0x20000`), bumped by `+0x18` with no end check |
| `+0x127AC8 .. +0x157AC8` | `0x0185A6B8` | `0x030004` | deferred resource-reference arrays (`deferred_ptrs`, `deferred_uids`, `deferred_count`) immediately following `bump_cursor` |

Full-binary xref audit (`dsff xref` across all of `Driver.exe` 1.04 `.text`):
every one of the 134 references to `0x01732BF0` is `mov ecx, 0x01732BF0`
calling one of 14 `ResourceManager` methods (`0x00BAE930`, `0x00BAEA10`,
`0x00BAECA0`, `0x00BAE770`, `0x00BAE790`, `0x00BAE9B0`, `0x00BAEA80`,
`0x00BAEBE0`, `0x00BADFB0`, `0x006BBA80`, `0x006BDCA0`, `0x00BAE610`,
`0x00BAE6B0`, `0x006A51B0`). `ResourceHash_Construct` (`0x00BAEE50`) is called
only once (`0x00BAE934`), `ResourceHashPool_Acquire` (`0x00BAED90`) only from
`0x00BAEA4B` (`0x00BAEA10`), and `ResourceHashPool_Remove` (`0x00BAEEA0`) only
from `0x00BAED7B` (`0x00BAECA0`). No other code references `+0x127AC0`
(`0x00BAEDA6`, `0x00BAEDCA`, `0x00BAEE87`, `0x00BAEEF5`, `0x00BAEEFE`),
`+0x127AC4` (`0x00BAEDB6`, `0x00BAEDBF`, `0x00BAEE80`), `0xAFC7` (`0x00BAEE5A`),
or `0x107AC0` (0 hits). Every lookup (`0x00BAEE00` from 6 callers plus the
inlined bucket walk at `0x00BAE7EF..0x00BAE835` inside `0x00BAE790`), insert,
and remove follows `node->next` pointers directly with zero pointer-range or
array-index assumptions.

The arena recycles its nodes: `ResourceHashPool_Acquire` pops `free_head`
(`+0x127AC0`) before bumping `bump_cursor` (`+0x127AC4`), and
`ResourceHashPool_Remove` pushes freed nodes back onto `free_head`. However,
once 45,000 resources are live simultaneously (`free_head == nullptr` and
`bump_cursor == 0x0185A6B0`), vanilla node #45,001 writes `uid_lo` over
`free_head` (`+0x127AC0`), `uid_hi` over `bump_cursor` (`+0x127AC4`), and its
bucket/value fields over `deferred_ptrs[0..3]` (`+0x127AC8..+0x127AD7`); the
very next `Acquire` sees a non-null `free_head == uid_lo` and faults reading
`[uid_lo + 8]`.

**Patch (`[render] resource_arena=1`, `tools/asi/src/mod_render.cpp`).**
Replaces the 30-byte free-list/bump block at `0x00BAEDB2..0x00BAEDCF` inside
`ResourceHashPool_Acquire` (which spans `0x00BAEDB6`, the site DSF Enhanced's
`ResourceArenaExtraNodes` patches) and the 15-byte free-list push at
`0x00BAEEF5..0x00BAEF03` inside `ResourceHashPool_Remove` (preflight-checked
all-or-nothing alongside `0x00BAEA4B` and `0x00BAED90`):

- Below 45,000 nodes (or an optional test-only `[render] resource_arena_stock_nodes`
  cap in `[1, 45000]`), behaviour matches vanilla with zero extra memory.
- Once the stock inline pool is full, `bump_cursor` stays parked at
  `+0x127AC0` (never overwriting `free_head` or `deferred_ptrs`) and further
  nodes come from lazy 4,096-node (96 KiB) `VirtualAlloc` slabs.
- Removed stock and overflow nodes both recycle through `free_head`, and live /
  peak / free / recycled-pop / remove counters feed `[archive] read_log=1`
  (`tools/asi/src/resource_usage.cpp`).
- Because `0x00BAEDB2..0x00BAEDCF` covers `0x00BAEDB6`, coexistence with DSF
  Enhanced (`ResourceArenaExtraNodes`) works in both load orders: whichever
  plugin loads second sees non-vanilla bytes at `0x00BAEDB6` and stands down
  cleanly.

* **Offline verification** (`tools/asi/build.ps1 -Test`): drives `Driver.exe`'s
  real `0x00BAEE50`, `0x00BAED90`, `0x00BAEE00` and `0x00BAEEA0` across 50,000
  entries with a canary at `+0x127AC8` (`deferred_ptrs`): `bump_cursor` parks
  at `+0x127AC0`, the canary is untouched, 5,000 overflow nodes allocate across
  2 slabs, all 50,000 look up and remove cleanly, and re-inserting 50,000 new
  keys reuses all 50,000 recycled nodes with zero extra slab allocations. Also
  verifies all-or-nothing stand-down when `0x00BAEDB6` is pre-patched,
  independence from `DSFEnhanced.DrawQueue`, and `resource_usage_selftest`
  accounting.
* **Confirmed-runtime (headless VM, 60 vehicle slots, `read_log=1`, `-SpoolTrace`,
  `-Traffic`, 2026-12-21):**
  - `vm2-20261221-114245` (standalone `dsfcars.asi`, no `dsf_enhanced.asi`,
    default 45,000 stock nodes, 6 probe cars driven 8 s each across SF):
    `stage=finished crashed=False`; hooks active at `00BAEDB2, 00BAEEF5`;
    `hash-issued 37775/45000`, `overflow 0 (0 slabs, 0 failed)`, `live 37470
    (peak 37775)`, `free 305 (peak 3558)`, `recycled 40476`, `frees 40781`
    (`live + free == 37775`, `frees - recycled == 305`), `invalid-cursor 0`,
    `hashFull 0`; `spool.log` matched `stock-issued 37775 / 45000 cursor
    0x01830158`.
  - `vm1-20261221-114705` (standalone `dsfcars.asi`, no `dsf_enhanced.asi`,
    overflow test `resource_arena_stock_nodes=25000`, same 6-car drive):
    `stage=finished crashed=False` (72 cockpit speed samples, top 100.8 mph);
    allocated 4 overflow slabs lazily at live 25,001 / 29,097 / 33,193 /
    37,289; final sample `hash-issued 37771/41384`, `stock 25000/25000`,
    `overflow 12771 (4 slabs, 0 failed, over-stock 7507)`, `live 37181 (peak
    37771)`, `free 590 (peak 3558)`, `recycled 40054`, `frees 40644`,
    `invalid-cursor 0`, `hashFull 0`; `spool.log` showed `bump_cursor` parked
    at `0x017E53B0` (`25000 / 45000`) with `free_head 0x20AB3338` pointing into
    an overflow slab (confirming overflow node recycling).
  - `vm1-20261221-115112` (with host `dsf_enhanced.asi` + `dsfcars.asi`, 60
    slots, cars 266/248/250): `stage=finished crashed=False`; `dsf_enhanced.log`
    activated `ResourceArena` first (`45000 stock + 135000 extension`);
    `dsfcars.asi` detected `00BAEDB6` already patched, stood down cleanly, and
    logged `resources: hash-arena expansion inactive (stock 36009/45000)`.

**MODL part index**, 85,000 UIDs (FUN_00494390), global.

### Runtime resource sampling (`[archive] read_log=1`, 2026-12-15)

`tools/asi/src/resource_usage.cpp` samples the shared resource counters and
the live `TrafficSpooler` / manager list counts on each main-loop pump when
`[archive] read_log=1` (zero polling when off), logging peaks every 10 s and
immediately on the first sample with no free UIDs, no free hash nodes, or an
out-of-range hash bump cursor. All addresses confirmed-static against
`Driver.exe` 1.04:

- MODL UID table (`00494300` / `00494390`): free head at `0x00FEE178 + 0x19F0A0`
  (`-1` when exhausted), live count at `+4` (capacity 85,000).
- Resource hash arena (`00BAED90` / `00BAEEA0`): owner `0x01732BF0`, 45,000
  24-byte nodes from `+0x20000` to `+0x127AC0`, recycled free list head at
  `+0x127AC0`, bump cursor at `+0x127AC4`. When `[render] resource_arena=1` is
  active, also logs `resources: hash-arena` with stock issued, overflow issued
  and slab count, live/peak, free/peak, recycled pops, and frees; `hashFull`
  only counts actual overflow allocation failures (while inactive, it retains
  the vanilla `cursor == kHashEnd && !hashFree` check).
- Deferred fixup list (`00BAE790`): count at `0x01732BF0 + 0x157AC8` (capacity
  16,384).
- Pending-submodel hash table (`00BBBE40` / `00BBBCA0`): `[0x019BBA74] + 0x30`,
  free count at `+0x34`, live count at `+0x38` (15,000 stock inline nodes).
- `TrafficSpooler` (`[Engine+0x214]`, `005A6D20`): list counts at `+0xD4`
  (traffic), `+0x340` (retiring), `+0x5AC` (retained), `+0x9A8` (operations),
  50 nodes each.
- Spool manager (`[spooler+0xDA8]`, `0059D1F7` / `0059E152`): 14 key lists at
  `+0x0C` (stride `0xC18`, count at `+0x08`, 256 nodes each; list 0 is vehicles).

VM measurements (Chapter 7 save, traffic on, `read_log=1`):

| Run | Setup | `uid` (/85,000) | `hash-issued` (/45,000) | `deferred` (/16,384) | `traffic`/`retiring`/`retained`/`ops` (/50) | `keys` veh/max (/256) | No-free / invalid-cursor |
| --- | --- | ---: | ---: | ---: | --- | --- | --- |
| `vm1-20261215-182045` | vanilla control, 35 slots, 45 s drive | 27,830 | 35,405 | 1,782 | 18 / 12 / 8 / 5 | 18 / 18 | 0 / 0 / 0 |
| `vm1-20261215-182925` | 60 slots, 721 packages, 87 unique Forza models, 8 mission vehicles, Chapter 7 → Epilogue → Chapter 7 (with transition fix) | 32,752 | 41,578 | 1,316 | 18 / 12 / 34 / 20 | 18 / 18 | 0 / 0 / 0 |

At 60 slots with rotating live pools, `uid` stayed at 38.5% of 85,000 and
`deferred` / key lists had wide margin. `hash-issued` peaked at 41,578 / 45,000
(92.4%) when `retained` reached 34 alongside 18 traffic models, then plateaued
at 41,578 across 50+ subsequent Forza model turnovers and both traffic switches
(all later allocations satisfied from recycled nodes; `hashFull = 0`). The
45,000-node hash arena was therefore the tightest shared limit (3,422 nodes of
headroom at 60 slots), now lifted by `[render] resource_arena=1` (above).

## Slot counts (for completeness)

SSLP +0x18.. sets slots per kind (35/2/2). The spool object holds at most 64
handlers in total and 64 per kind. The graphics pools have their own fixed
counts (0x00FD261C = 35, 0x00FD2624 = 2, 0x00FD262C = 2), and FUN_00BB5690
clamps the slot index, so raising SSLP slots alone would put extra cars into
the last graphics slot. More detail per car doesn't need more slots.

## Test results (confirmed-runtime, runs `20261022-031004`, `-031132`, `-031259`)

All three load, spawn, drive and switch to the cockpit with no crash:

| Archive | Result |
| --- | --- |
| `lim-pad-under.sp` (VEHC 0x27F000) | works |
| `lim-pad-over.sp` (VEHC 0x30A000, heap read path) | works |
| `lim-nonr-raise.sp` (NONR 0x80000, SSLP +0x08 raised) | works |

The oversized read succeeded with an available heap buffer. A bigger NONR
needs a corresponding SSLP header. The old 0x29B000 MDXN crash was most likely the UID scheme of
that build (counter in UID byte 7, `upvh.md`), not its size. `port_car.py
--mdxn-limit 0x2C0000` lifts the vanilla-maximum MDXN cap.

## Test plan (run; results in "Test results" above)

All archives are in `out/`, built from `out/dngvehicles.clone.sp` (the
confirmed working Desanne clone, ID 304 at VEHC 450..452) with a one-off variant script
(`spool_variants.py`, since removed). Each changes one thing. Spool and spawn 304 as
in the clone test.

| Archive | Change | Expected if the hypothesis holds |
| --- | --- | --- |
| `lim-pad-under.sp` | VEHC 450 padded to 0x27F000 (read size exactly 0x280000) | works, static buffer |
| `lim-pad-over.sp` | VEHC 450 padded to 0x30A000, e5-big's size | crashes if the heap read path is the problem |
| `lim-nonr-raise.sp` | VEHC 450 NONR padded to 0x80000, SSLP +0x08 = 0x80000 | works |
| `lim-nonr-overflow.sp` | same NONR, SSLP unchanged (optional negative control) | heap overflow; may crash late or not at all |

The padding is an unknown `PADD` child at the end of the VEHC (or NONR).
FUN_00858A70 skips unknown VEHC children, and LoadTaggedResources only loads
tags it has providers for, so the geometry the game sees is identical.

`lim-nonr-overflow.sp` is not among the three runs. Both pad archives worked.
Those runs used the unmodified game buffer. The e5-big build's
content (vertex buffers of 29,919 and 18,052 vertices, 404 submodels, part
LODs with 41 submodels) is within every limit found here, and its crash is put
down to the UID scheme of that build ("Test results").

Running `tools/game/dump-spool-limits.ps1 -Every 5` beside any of these
prints pool 8 to 11 slot usage (bytes and nodes, worst slot), the UID list
counter and the spool buffer state, so it also measures the real vanilla
headroom.

## Tools

- `dsff vehicle_limits <archive> [--vehc N ...]`: vanilla maxima per kind,
  or one entry checked against the NONR buffer and the 0x280000 threshold.
- `spool_variants.py` (since removed): built the archive variants above (`--pad-vehc`,
  `--pad-nonr`, `--sslp-nonr`, `--sslp-slots`).
- `tools/game/dump-spool-limits.ps1`: read-only runtime view of the budgets.
- `tools/ghidra/SpoolExplore.java`: the Ghidra explorer used here.
