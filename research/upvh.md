# UPVH vehicle hierarchy, and why converted cars crashed

Updated: 2026-12-25

Static analysis of build 1.04. File offsets are relative to the UPVH payload
(Saloon 15, VEHC 3, spool 266, 0x42B0 bytes, unless stated). Code addresses
are VAs in `Driver.exe`. Evidence levels follow `dngvehicles.md`.

Tools: `dsff upvh summary <archive> --id N [--tables]` prints the
decoded hierarchy; `dsff upvh lint <archive> --id N --vanilla <vanilla.sp>`
checks a converted car against the rules below. Ghidra script:
`tools/ghidra/FindScalars.java` (scalar/FourCC search, vtables, callers).

## The crash: UIDs with bit 63 set (confirmed-static)

The engine stores a resource reference in one 8-byte slot. Before
resolution the slot holds the 64-bit UID. After resolution it holds a
pointer, and the engine marks that by setting the sign bit of the high
dword. Every resolver checks the sign first:

```c
if ((int)hi >= 0 || (lo & hi) == 0xFFFFFFFF)
    obj = lookup(lo, hi, type);   // FUN_00BAE770 -> hash table FUN_00BAEE00
else
    obj = (void *)lo;             // already resolved: use the low dword as a pointer
```

This pattern appears in FUN_00BAE010 (submodel, tag `_SML`), FUN_00BAC2B0
(material, `_MAT`), and the vertex and index buffer lookups in the SBMC loader
FUN_00BBB510 (`_VRT`, `_IDX`). The MODL loader calls the first two for every
submodel UID in every LOD (FUN_006A58F0).

So a UID whose byte 7 (in archive byte order) is 0x80 or more is not looked
up. The engine dereferences its low dword as an object pointer and crashes.

- All 46,813 resource UIDs in the vanilla archive (SBMC, VXCK, IXCK, TEXC,
  MACO) have byte 7 between 0x27 and 0x2D.
- `forza2dsf.py` used to build UIDs as `4 random bytes + struct.pack(">I", counter)`.
  Byte 7 was the counter's low byte, so UIDs 0x80 to 0xFF of each 256 were
  "resolved pointers". The vertex and index buffer UIDs are allocated after
  the submodels, so once a build makes more than 127 submodels, every
  submodel's buffer references are poisoned.
- Every archive in `out/` that crashed in game has such UIDs in the full
  entry (v-under: 130 submodels, buffer UIDs ...83 to ...86; v-keep, v-fill,
  v-both, 370z, e5-big). Every archive that loaded has none: the clone, e1,
  e4, k-body, k-none, hollow and hollow-l3 add fewer than 128 new UIDs. The
  exterior entry (41 or 42 submodels) never reached 0x80, which is why its
  full replacement always worked.

The "host submodels must exist" result was a coincidence. The builds that
kept host geometry happened to create fewer than 128 new UIDs. Nothing in
any game file references the host's submodel UIDs outside VEHC 3's own DRSP
and MODL. A sample of 24 submodel UIDs, in both half orders, appears nowhere
else in the install, `Driver.exe` included. UPVH holds no submodel, buffer,
material or texture UIDs.

The fix, vanilla-shaped UIDs (rule 1 below), loads a full replacement with
130+ new submodels (runs `20261022-004457`, `-004637`; `in-game-tests.md`).
Every ported car since uses it.

## Other cross-entry references (confirmed-static)

- The interior entry (N+1000) uses one material that only the full entry's
  MACO defines (266: `0012b0699ef6c428`).
- The exterior entry (N+2000) uses one texture that only the full entry's
  TEXC defines (266: `0012b06153f4c428`).
- UPVH's LOD-link table refers to interior and exterior MODL part UIDs
  (below). Rebuilding a MODL must keep its part records and their UIDs.
  `rebuild_modl` already does this.

## MODL part UIDs are global keys too (confirmed-static, fix confirmed-runtime)

The MODL loader registers every part UID in a global table (FUN_00494390,
table at 0x0113A1F8), like the resource UIDs. In the vanilla archive all
6,139 part UIDs across the 450 entries are unique, and none is also a
resource UID (`out/dmg/partscan.py`). Per vehicle the part UIDs appear only
in the three MODLs and in the full entry's UPVH, always with the 32-bit
halves swapped there (Desanne: 41 part UIDs, 56 UPVH references):

| UPVH field | Refers to |
| --- | --- |
| header +0x04 | MODL part 0 of the full entry (the model UID) |
| record +0x00 | a full-entry part (28 records on the Desanne; the 4 wheels share part 31) |
| LOD link, both halves | interior and exterior parts (8 links: 4 interior, 8 exterior references, 4 of them the wheel part) |
| attachment +0x10 | the exterior wheel part (all 6 attachments) |

`clone_vehicle.renew_uids` used to renew only resource UIDs, so every
ported car kept the Desanne's 41 part UIDs, and so did every other ported
car. In run `20261022-024010` (vanilla 266 spawned first, then 304, 305, 306)
the Skyline turned into a damaged gold Desanne in chase view right after
the probe called `VehicleLodSpooler.RequestVehicle(266)`, which re-spooled
266's interior and exterior (the log shows 266 `interior=true
exterior=true` afterwards, 305 evicted). The car's own UPVH then resolved
its LOD links and records through part UIDs that now also belonged to the
loaded 266 (confirmed-runtime for the symptom; which lookup returns the
other vehicle's part is a hypothesis: no Ghidra trace yet). The Skyline had
been damaged just before, but the damage was probably a coincidence: the
swap also explains the bumper hanging from the Desanne's own rear-bumper
part. Fix: `renew_uids(parts=True)` gives the MODL parts fresh vanilla-shaped
UIDs (byte 1 = 0x12, byte 7 = 0x2D) and rewrites the four UPVH fields
above (`remap_upvh_parts`), then checks that no old part UID remains in
any leaf in either half order. Result in game: see `in-game-tests.md`,
"Fix4".

Nothing else in the three cloned entries points at another vehicle: every
SBBH material and buffer, MDID entry, VXDP/IXDP dependency, MARP texture and
MODL LOD submodel UID resolves inside the clone, apart from the engine's
shared materials, which no vehicle defines (`out/dmg/uidscan.py` on
`out/fix3/ported-fix3.sp`).

`upvh.py lint` now checks this for every car (`foreign_uids`): no resource
or part UID the car defines may be defined by another vehicle, and no UID
it references (SBBH, MARP textures, MDID, VXDP/IXDP, MODL LOD lists, the
UPVH fields above) may be one only another vehicle defines. No vanilla
vehicle trips it; all three fix3 cars do (41 shared part UIDs each).
`port_car.py` runs it on every car, and checks part UIDs as well as
resource UIDs for clashes before writing. `upvh.py lint --allow-shared`
skips it for clones made without `--new-uids` (`port_car.py
--share-host-uids` passes it).

The DRSP loader FUN_00BBB8E0 makes seven passes over DRSP in a fixed tag
order (TEXC, GPCH, MACO, SBMC, VXCK, IXCK, MDID). Child order inside DRSP
doesn't matter. Resources go into global tables keyed by UID, so UIDs must
be unique across every loaded vehicle. Sharing them between a clone and its
source is fine because the data is identical.

## UPVH layout (confirmed-static)

All 150 vanilla UPVHs parse with this layout: the tables end exactly where the
PDL starts, and the PDL runs to the end of the payload. Record index fields
never exceed their table's count.

### Header, 0x60 bytes

| Offset | Type | Saloon 15 | Meaning |
| ---: | --- | --- | --- |
| 0x00 | char[4] | `AWHF` | magic |
| 0x04 | u32 | 0x28954752 | model UID, high dword |
| 0x08 | u32 | 0x31691200 | model UID, low dword; together MODL part 0's UID in all 150 |
| 0x0C | u32 | 26 | hierarchy type |
| 0x10 | u32 | 77 | record count |
| 0x14 | u32 | 266 | hierarchy ID = spool ID |
| 0x18 | u32 | 0xC80 | PDL size (`spec+0x489C`, passed to `00BD6490`) |
| 0x1C | u32 | 0 | optional post-PDL blob byte size (`spec+0x48A4`, passed to `00BD64A0`; 0 on 150/150) |
| 0x20 | 4 bytes | 0 | unused (0 on 150/150) |
| 0x24 | u16 | 0 | optional table count (`spec+0x4878`, stride 0x40, indexed by rec `+0x24`; 0 on 150/150) |
| 0x26 | u16 | 0 | animation key count (`spec+0x4888`, stride 0x10; 13 vehicles, 4 to 24) |
| 0x28 | u8 | 28 | markers (`00890326: movzx edx, byte ptr [eax+0x28]`, `spec+0x486C`, stride 0x20) |
| 0x29 | u8 | 0 | optional table count (`spec+0x4870`, stride 0x30, looped at `008903E3..008904B4`; 0 on 150/150) |
| 0x2A | u8 | 20 | hinges (`spec+0x4868`, stride 0x30) |
| 0x2B | u8 | 24 | bodies (`spec+0x4864`, stride 0xB0) |
| 0x2C | u8 | 2 | seats / gauges (`spec+0x487C`, stride 0x30) |
| 0x2D | u8 | 2 | mirrors (`spec+0x4880`, stride 0x10) |
| 0x2E | u16 | 0 | animation descriptor count (`spec+0x4884`, stride 0x10) |
| 0x30 | u16 | 0 | optional table count (`spec+0x4874`, stride 0x30, between bodies and markers, indexed by rec `+0x2E`; 0 on 150/150) |
| 0x32 | u16 | 15 | lights (`spec+0x488C`, stride 0x40) |
| 0x34 | u16 | 0x0CE8 | unread in `Driver.exe` 1.04 (`008902C0` skips it; 148/150 = 0x0CE8, 192 and 257 differ here and at 0x54) |
| 0x36 | u16 | 8 | LOD links (`spec+0x4890`, stride 0x10) |
| 0x38 | 24 bytes | 0xFF | unread in `Driver.exe` 1.04 (0xFF fill on 150/150) |
| 0x50 | u16 | 6 | attachments (`spec+0x4894`, stride 0x20) |
| 0x52 | u16 | 4 | wheels (`spec+0x4898`, stride 0x20; 6 in 10 vehicles: VEHC 96, 210, 270, 330, 345, 399, 414, 417, 423, 432) |
| 0x54 | 12 bytes | `ecf31c3d 4dcafb46 82e5e6a5` | unread in `Driver.exe` 1.04 (same exporter constant in 148/150, not 192, 257) |

DPL kept a format byte in the low byte of 0x04. DSF doesn't: 0x52 is part of
the UID.

### Tables, in file order after the records

| Table | Entry | Saloon 15 at | Contents |
| --- | ---: | ---: | --- |
| records | 0x50 | 0x0060 | see below |
| hinges | 0x30 | 0x1870 | vec4 pivot, vec4 axis, f32 limit, f32 param, 8 zero bytes |
| bodies | 0xB0 | 0x1C30 | 3x4 rotation, vec4 position, vec4 (inertia xyz, mass), 4x4 matrix, 0x20 zero bytes |
| markers | 0x20 | 0x2CB0 | vec4 position, vec4 quaternion |
| seats | 0x30 | 0x3030 | really gauges (`cockpit.md`, "Gauges"): vec4 needle pivot, vec4 dial quaternion, u32 gauge id (1 tachometer, 2 speedometer), u32 sweep (degrees per 5000 rpm / per 80 mph), u8 hide flag, 7 zero bytes |
| mirrors | 0x10 | 0x3090 | vec4 position |
| anim_descriptors | 0x10 | 0x30B0 | +0x2E rows, including unbound tracks |
| anim_keys | 0x10 | 0x30B0 | +0x26 rows. See "Panel animations" below |
| lights | 0x40 | 0x30B0 | vec4 position, vec4 direction, f32 π, f32 π, u32 id, u32 flags, vec4 junk |
| LOD links | 0x10 | 0x3470 | u64 interior part UID, u64 exterior part UID, halves swapped, -1 = none |
| attachments | 0x20 | 0x34F0 | vec4 position, 16 bytes (an exterior part UID, then junk) |
| wheels | 0x20 | 0x35B0 | vec4 hub position, vec4 quaternion ((0,1,0,0) left, identity right) |
| PDL | | 0x3630 | collision, see below |

Several fields hold values that look like leftover exporter memory: record
+0x44 to +0x4F, the fourth vec4 of each light, and half of each attachment.

Saloon 15's hinges, from the records that use them:

- doors: vertical axes at (±0.923, -0.052, 1.001) and (±0.922, -0.052, -0.108)
- bonnet: hinge 12, x axis, param 24
- boot: hinge 17, x axis, param 15
- bumpers: hinges 11 and 19, z axis, limit 0.1257, param 4000
- wheels: hinges 4, 6, 14, 15, limit 0, at the hub positions

The wheel hubs appear twice, as hinges 4, 6, 14 and 15 (0x1930, 0x1990,
0x1B10, 0x1B40) and as the wheel table (0x35B0 to 0x3610).
`forza2dsf.patch_hubs` takes the hubs from the host's own wheel table and
moves every hinge pivot within 10 cm of a hub with it (on the Desanne
hinges 3 to 6, 14 and 15; `hosts.md`, "What used to assume the Desanne").
Hinges 3 and 5 (0x1900, 0x1960, records 32 and 34, roles 156 and
155) pivot next to the front hubs, so moving them with the wheels is
probably right.

### Records, 0x50 bytes, depth-first

| Offset | Type | Meaning | Evidence |
| ---: | --- | --- | --- |
| 0x00 | u64 | part UID with halves swapped (MODL order = bytes 4..7, 0..3), or -1 | confirmed-static |
| 0x08 | u16 | record type: 4 root, 5 chassis, 1 part, 2 wheel, 3 marker, 17 light, 18 seat | confirmed-static |
| 0x0A | u16 | role enum: wheels 27 to 30, body part kinds, marker kinds. Not a submodel index (tested). | confirmed-static |
| 0x0C | u32 | **descendant subtree bitmask** (spans `+0x0C..+0x0F`, 10,959/10,959 exact via `upvh.subtree_masks`): bit `(d.type - 1)` for every strict descendant `d` (bit 0 = type-1 part, bit 1 = type-2 wheel, bit 2 = type-3 marker, bit 4 = type-5 chassis, bit 16 = `+0x0E` bit 0 type-17 light, bit 17 = `+0x0E` bit 1 type-18 seat/gauge), plus bit 30 (`0x40000000`, `+0x0E` bit 14) iff any strict descendant has `hinge >= 0`. Bit 31 is always 0. Read by `0088D810` / `0088D930` (mask table `0x00E39C88`: `0x21`, `0x42`, `0x40000000`), `0088D440`, `00885E80`, `0088D540`, `0086FBD0`, and `== 0` leaf-skip checks in `0088E310` (`0088EFB4`) and 12 other walkers | confirmed-static (and runtime for bit 0) |
| 0x10 | u32 | **panel damage / swing / mirror flags** (spans `+0x10..+0x13`): bit 0 = `can_open` / panel damage enabled (`00880280`, `0087EA00`, `0089DE20`; 1 on all 3,717 type-1 records, 0 on all non-parts except 14 wheels ignored by `00880460`); bit 1 = `can_detach` (`00880280`, `00884BF0`, `0089DE20`; cleared at load time on doors `31,32,52..57` and roles `{0x0E,0x58,0x8F,0x90,0xC0}` + sid 289 role 5 by `0088E3F0..0088E3F6`); bit 2 = `has_spring_mirror` (`00874B00`, `008A3820`; `mirror >= 0` on 10,959/10,959); bits 16..21 (`+0x12` bits 0..5) = signed hinge axis (`0x01=-X, 0x02=-Y, 0x04=-Z, 0x08=+X, 0x10=+Y, 0x20=+Z`; runtime tests only `!= 0` alongside bit 0 to allow damage states 2/3); bits 22..23 = front/rear damage zone (0 on 10,959/10,959 on disk, overwritten at load time by `0088E401..0088E439` using `0088C770`). Bit 24 read only by dead uncalled `0088CE30`; bits 3..15 and 25..31 have **zero readers** in `Driver.exe` 1.04 | confirmed-static |
| 0x14 | u16 | subtree size, self included (root = record count) | confirmed-static |
| 0x16, 0x18 | u16 | 0x18: how many hinged records among this one and its ancestors end their subtree where this one's ends (the hinge transforms popped there); 0x16 the same on a leaf (not the list's last), else 0. 10,956 of 10,959 vanilla records (recounted 2026-10-29 with `damage._tree_fields`); three headlights on hosts 210 and 217 differ. Left stale by a record move, the game crashed (`damage.md`, "Mirrors that hang beside the car") | confirmed-static; the crash confirmed-runtime |
| 0x1A | i16 | marker index | confirmed-static |
| 0x1C | i16 | hinge index | confirmed-static |
| 0x1E | i16 | body index | confirmed-static |
| 0x20 | i32 | collision model offset from PDL+0x10, or -1 | confirmed-static |
| 0x24 | i16 | optional `spec+0x4878` table index (wheels in `008A3820`/`008A3F40`, type 6 in `0089D79F`); `-1` on 10,959/10,959 | confirmed-static |
| 0x26 | i8 | seat index | confirmed-static |
| 0x27 | i8 | mirror index | confirmed-static |
| 0x28, 0x29 | i8, u8 | first animation descriptor and count, -1 and 0 if none | confirmed-static |
| 0x2A | i16 | running number over part and wheel records (wheels share 0): the panel-data index (vertex semantic 9 byte 1, `damage.md`) | confirmed-static |
| 0x2C, 0x2D | u8, u8 | `+0x2C` (1/2/3/5 on disk): **zero readers** in `Driver.exe` 1.04. `+0x2D`: cargo detach flags read only by `0089DAA0` (`0089DBA4`/`0089DBD4`) when `role == 0x58` (0 vanilla instances; bits 0..1 are 0 on 10,959/10,959) | confirmed-static |
| 0x2E | i16 | optional `spec+0x4874` table index (`0088E4BD`, `0088E720`, `0088C9F0`); `-1` on 10,959/10,959 | confirmed-static |
| 0x30 | i16 | light index | confirmed-static |
| 0x32 | u16 | chassis-variant visibility bitmask (`vmask`; `0088CC50`, `00871EC0`; `0xFFFF` on 10,878/10,959) | confirmed-static |
| 0x34 | i16 | running number over most part records: the panel-transform slot (vertex semantic 9 byte 0, `damage.md`) | confirmed-static |
| 0x36 | i16 | root-hull PDL primitive byte offset (multiples of `0x60`), paired with `+0x3C` count (`00871F59`, `0089C51F`); `-1` on 10,942/10,959 | confirmed-static |
| 0x38 | i32 | alternate/damaged PDL collision model offset from PDL+0x10 (`00883904`, `0089B1CD`, `0089B7A0`, `0089C7CA`, `0089D635`); `-1` on 10,958/10,959 (`sid=273 rec=29` = `2960`, the sole trailing PDL model in vanilla) | confirmed-static |
| 0x3C | u16 | root-hull PDL primitive count paired with `+0x36` (`0` on 10,942/10,959; `1` or `4` on 17 records) | confirmed-static |
| 0x3E | i16 | LOD-link index | confirmed-static |
| 0x40 | i16 | attachment index | confirmed-static |
| 0x42 | i16 | wheel index | confirmed-static |
| 0x44 | u32[3] | `+0x44` is overwritten in place at load time on wheel records (`+0x42 >= 0`) with the `00494390(uid)` part handle (`008907D5..008907F5`), never read before overwrite; `+0x48` and `+0x4C` have **zero readers** in `Driver.exe` 1.04 (exporter leftovers `(1, 4, ptr)` on 148/150 cars) | confirmed-static |

Type 3 markers include the steering-wheel hub (47, see `cockpit.md`) and
the **driver and passenger seats (10 and 11)**. The Desanne's seats are at
(±0.425, -0.306, 0.067). In all 147 vanilla cars with a steering marker,
role 10 sits within 2 cm of its x coordinate. The median offset from role
10 to the eye (VO3D 430..432) is (0, 0.737, -0.080), with y ranging from
0.64 to 0.84 m (`out/glassdbg/seat_survey.txt`, confirmed-static).
Early conversions that kept the Desanne's seat placed the driver's head
above the roof on lower cars.

The [marker audit](marker-roles.md) identifies the seat readers at
`005606D0` and `005606F6`. Roles 63 and 64 supply front and rear glass
positions for shattering and camera distance calculations. Role 86 is a
trail attachment. The audit found no static reader for the roof marker
(92) in Driver.exe 1.04.

Glass vertices bind through semantic 9 to type 1 role 8 panel records
(Desanne record 29 for the windscreen and 61 for the rear window,
see `vehicle-model.md`).

Saloon 15 has 77 records: root, chassis (MODL part 0), 26 parts, 4 wheels
(all pointing at MODL part 31), 28 markers, 15 lights, 2 seats. MODL parts 7,
8, 23 and 25 have no record; static RE confirms all 620 such unreferenced
kind-0 MODL parts across the 150 vanilla vehicles are unreachable dead
exporter duplicates of the role-38 chassis (`vehicle-model.md`, "Runtime use
of MODL part boxes and unreferenced parts").

### Why 3–4% of vanilla records differed from their `(type, role)` mode (confirmed-static)

Exhaustive static RE across `Driver.exe` 1.04 (all 385 2-hop vehicle/hierarchy
functions rooted at `008902C0` and `0088E310`) explains every single deviation
previously observed in `+0x0C` bits 2..15, `+0x0E`, `+0x10`, `+0x12`, and `+0x2C`:

1. **`+0x0C` bits 2..15 & `+0x0E` (really one `u32` at `+0x0C`):** They are
   not a function of `(type, role)` at all — they are a pure tree-shape
   descendant bitmask (`upvh.subtree_masks`: bit `d.type - 1` for every strict
   descendant `d`, plus bit 30 if any strict descendant has `hinge >= 0`).
   This matches **10,959 / 10,959 (100.000%)** vanilla records. A panel has
   `+0x0C` bit 2 (`0x04`) iff it has a type-3 marker descendant; `+0x0E` bit 0
   (`0x00010000`) iff it has a type-17 light descendant; `+0x0E` bit 1
   (`0x00020000`) iff it has a type-18 gauge descendant; and `+0x0E` bit 14
   (`0x40000000`) iff it has a hinged descendant.
2. **`+0x10` & `+0x12` (really one `u32` at `+0x10`):**
   - Only bits `0`, `1`, `2`, and `(bits 16..21 != 0)` are read from disk at
     runtime (`FLAG_RUNTIME_MASK = 0x003F0007`).
   - Bit 2 (`0x04`, wing-mirror spring) equals `mirror >= 0` on **10,959 / 10,959**.
   - Bit 0 (`0x01`, panel damage) equals `type == 1` on **10,945 / 10,959**
     (100% of all 3,717 type-1 parts; the 14 exceptions are type-2 wheels
     skipped by `00880460`).
   - Bits 16..21 (`+0x12` bits 0..5) encode which signed hinge axis the panel
     swings around (`-X=1, -Y=2, -Z=4, +X=8, +Y=16, +Z=32`), explaining why
     front- vs rear-hinged bonnets, suicide rear doors, and left/right parts
     differ in `+0x12`; runtime readers (`00880280`, `0087EA00`, `0089DE20`)
     only test `(flags & 0x003F0000) != 0`.
   - Bits 22..23 are always 0 on disk (`10,959 / 10,959`) and overwritten at
     load time by `0088E401..0088E439` (`front_damage_zone` / `rear_damage_zone`).
   - Bits 3..15 (including `0x0100..0x0500` on wheels and `0x8000`) and bits
     25..31 (`+0x12` `0x0200`, `0x8000`) have **zero readers** in `Driver.exe`
     1.04 (bit 24 is read only by dead uncalled `0088CE30`), accounting for the
     remaining `+0x10`/`+0x12` spread.
3. **`+0x2C` / `+0x2D`:** `+0x2C` (`u8`) has **zero readers** in `Driver.exe`
   1.04; `+0x2D` (`u8`) is read only for `role == 0x58` cargo props (`0089DAA0`,
   0 vanilla instances, bits 0..1 always 0 on 10,959/10,959).

Consequently, `upvh_writer.make_header` + `upvh_writer.make_record` +
`Tree.encode(derive_flags=True)` reconstruct all **150 vanilla UPVHs (10,959
records)** with zero host template bytes, matching 100% of every confirmed-static
runtime-read header and record byte (`tests/test_upvh_writer.py`).

### Panel animations

**Confirmed-static (#818).** Of 10,959 records in the 150 PC hierarchies,
10,940 have `ff 00` at +0x28. The other 19 are parts in the 13 hierarchies
with animation data. Their ranges in record order cover the descriptors
exactly once. Each vehicle has N descriptors (the sum of +0x29), followed
by 4N keys. Both entries are 16 bytes. The [loader](panel-playback.md)
reads descriptor and key counts independently at +0x2E and +0x26. Only
the stock ratio permits the 20-byte shortcut per key. Keep unbound
descriptors in the count. The MP4-12C (225) has three pairs of tracks,
starting at 0, 2 and 4. Its spoiler owns only the last pair.

For descriptor i, the first five little-endian u16s are the kind, 4i, 2,
4i+2, 2. The two runs of keys are translation and rotation. Each key holds
three floats and time in seconds. For the CTR3 (240), the two translation
keys go from zero to (0, 0.18136, -0.08334) m at 0.6 s with no rotation.
That predicts the whole panel rising 18 cm and going aft 8 cm. Its
role-124 record 70 links descriptor 0 to transform slot 21, model 23.
The RT12 (243) also has a role-124 part but no track. Transform and
damage indices are independent of this range (vertex semantic 9,
`damage.md`).

Only six donors animate role 124. The others have different tracks.

| Vanilla IDs | Animated roles | Descriptor kinds | Ports in the 721-car build |
| --- | --- | --- | ---: |
| 139, 279, 240, 242 | 124 | 1 | 8, 7, 15, 1 |
| 225 | 0, 0, 124 | 0 and 1 each | 6 |
| 226 | 124 | 0 and 1 | 9 |
| 224 | 0 | 0 | 7 |
| 160, 202 | 0 | 3 | 5, 1 |
| 287, 302, 188 | 0 | 4 | 0 |
| 289 | 5 | 2 | 0 |

**Source and binding (#818).** A Forza `winga` is an upgrade section.
On the FH1 Rt 12 R it includes the lid, both uprights and the high stop
lamp (22 of 3,651 triangles at LOD 1). The majority vote assigns all of
it to role 124. Keep that damage part, its hinge and its crush field.
Use the vanilla empty range for its animation if CarAttribs.xml contains
no in-race wing track. The source may omit the Animations element (FM4
962C), leave it empty (Rt 12 R) or animate another part (F40 headlights).
Missing or unparseable XML leaves the donor alone.

Of 46 ports on those six donors, 13 declare an Animation or animation
with `inrace="true"` or `"1"` and a wing rootbone (`wing`, `wing_root_LOD0`,
`root_winga_LOD0`). All 13 source ZIPs include CarAnimationEvents.xml,
car_skeleton_lod05.gr2 and car_animations_lod05.gr2. The F40 is the only
other one with these files. The rule uses the source for articulation
only. DSF still supplies the trigger and motion. Of the 33 fixed bindings,
21 have no drawn triangles on that record, eight use it at LOD 1 (two
plates only), and four use it only in lower detail. Nine of the 13
articulated cars use the record at some LOD, seven at LOD 1. See #823 for
the existing gaps in their assignments.

**Confirmed-runtime.** In paired VM runs `vm1-20261220-161918` and
`vm1-20261220-162255`, the same copies of the installed build's car
chunks differed only in those record ranges. With the rear camera
following at 0, 120 and 0 mph (shots 02–04, measured 53.64 m/s in 03),
the Rt 12 R's lid rose and returned before the change and stayed seated
afterwards. Full visual damage, forced opening and removal still ran
(05–07). Vanilla 240 deployed its blade and 243 stayed fixed. The Rt 12 S
stayed fixed in chase view in both runs (its 2,303 triangles use slot 0
there, but LODs 3 and 4 use the spoiler). The Audi R8 and Boxster S
still deployed. These are observations at the two speeds, not a
measurement of the switch point.

### Chassis variants (confirmed-static; the symptom confirmed-runtime)

39 vanilla vehicles have more than one chassis record (type 5): roles 257,
258, 259, 513, 1280, 1281, 1282 or 1 next to the usual 256 (Taxi 01-04,
Tanner, 172, 210, 211, 217 Rally 04 with four...). Each has its own full-entry
MODL part and its own LOD link to an interior and an exterior part. On 172
(70's Muscle 04) the role-257 parts hold a second copy of the body (part 0's
triangles plus a few more, in all three entries). The game draws that copy:
converted cars filled only part 0, so the Forza Cuda on 172 showed only its
wheels, the driver and his hands (runs 20261022-163835, -164332, -164459,
`out/cuda/variants.jpg`); on 193 (one chassis record) it rendered.
`src/dsfforza/convert/chassis_variants.py` copies part 0's submodels (new UIDs, same
vertex and index ranges) into every extra chassis part after conversion, and
`upvh.py lint` fails a car whose variant parts are empty while part 0 is
not. 24 of the 137 usable hosts have variant parts (`uv run
dsff chassis_variants <vanilla> --ids ...`). In the 40-car test drive, 8
cars sat on such hosts; only the 257-role ones are known to go invisible
(the Cuda; the 250 GTO on 210 is untested); cars on 1281 hosts (M3 E30, RX-7,
S2000, Firebird, 300SL, 2000GT) were not reported, so the game probably
draws 257 but not 1281 by default (hypothesis). Which variant the game
picks, and when, is not traced.

### Exhaust markers (confirmed-static; fix confirmed-runtime)

**Where the game reads them.** `FUN_0088E310` (the UPVH parser, decompiled
in `out/ghidra/gauges7`) takes every marker record (type 3) with role 0x4D
(77) as an exhaust: it copies the marker's position (+ the model offset at
spec+0x35F0) and quaternion into a 0x2C-byte slot at spec+0x39A0, with the
record index and the body of the nearest ancestor that has one, and counts
the slots in the byte at spec+0x4931. The role-0x57 array starts at
spec+0x3A50, so there is room for 4 slots and no bounds check.
`FUN_00881DD0` builds a matrix from each slot's quaternion and position and
emits particle effect 13 there (`FUN_00498F60`), with an intensity that falls
with the car's speed: the smoke shows most at a standstill. The engine
sound's emitter B sits at the first slot (`engine-sound.md`).

**Vanilla fleet** (`out/exh/vanilla_markers.py`): 0, 1, 2 or 4 exhaust markers
(13, 33, 80 and 24 cars; 289 total), one per tailpipe, as children of the
exhaust parts (role 136 at -x, 15 at +x) or of the body (38). The flow is the
marker's local -z; 139 of 289 vanilla markers carry non-identity quaternions:
Classic 06's right-hand side exit has (0, -0.71, 0, 0.71) turning -z onto +x,
angled rear tips turn about y (Saloon 15 / Desanne id 266: ±12.1°; id 241: ±35°),
and downturned pipes tilt about x (id 130: -30.0°; Classic 04 id 153: -30.8°;
id 154: -65.3°; id 146: -72.4° pitch with ±35° yaw; id 238: -81.7°). Inspecting
the vanilla exterior meshes of ids 153, 154, 146, 238 and 266 shows every marker
sitting at the centre of the open rim plane and pointing along its outward
normal.

**Original exhaust placement.** Keeping the host's markers
put smoke and backfire at the host's pipe positions. The Focus ST inherited
two Giulietta markers (host 127, x ±0.49 m) 15 cm inside the bumper,
although its twin outlet sits in the centre of the diffuser.

The first version of `exhaust.py` looked for openings in the outermost
4 cm of connected `exhaust*` pieces. The later roster measurements
(#529 and #684 below) explain how the converter now selects outlets and
refines their rim planes.

The original fix copied or removed host markers under the same parent
to match the number of openings, up to four.
The Focus's single twin tip took two markers, one per half. When no
opening was found, the damage plan mapped the host's markers between the
two body boxes.

**Survey** over the 573 cars of `out/final` (`dsff exhaust survey`,
`out/exh/survey5.json`), per car the worst marker's distance to the nearest
Forza opening:

| | cars | median | 90th pct | max | over 10 cm |
| --- | ---: | ---: | ---: | ---: | ---: |
| before (host's markers) | 524 | 0.29 m | 1.55 m | 3.31 m | 424 |
| after | 524 | 0.00 m | 0.00 m | 0.11 m | 1 |

The remaining offsets are the two halves of twin openings (a quarter of the
opening's width from its centre). Openings per car: 132 one, 312 two, 4
three, 87 four, 1 ten (the 250 Testa Rossa's side pipes, 4 markers). Marker
counts changed on 200 cars (4 -> 2: 67, 2 -> 1: 69, 2 -> 4: 44, 1 -> 2: 11,
others 9). No tip on 37 cars: 29 have no `exhaust*` section (exhaust modelled
in the body: F40, Viper, 360, SLR, LMPs...), 8 have one with no opening the
rules accept (Leaf, CT200h, RAV4 Sport, R15 TDI, Sagaris, Corvette
Stingray 67, Kenworth T440, the tour bus: a flat panel, pipes along the sills
or far inside the body, flows other than back or sideways); 34 of the 37 get
the box-mapped host markers. The 15 cars on hosts
without exhaust markers (Classic 10, Bus 01, Saloon 13, Mini Car 06) stay
without exhaust effects, as their hosts are (issue #64; the 37 tipless cars:
#65).

**In-game check (confirmed-runtime).** The six-car VM comparison
(`out/exh/before` and `out/exh/after`) showed idle smoke at the centre
outlets on the Focus ST and Corsa VXR, all four M3 E92 tips, the Miata's
single right pipe and the GT-R GT1's side exits. Adding two records on
the M3 and removing two on the GT-R caused no crash. Runs
`vm-20261025-080435`, `-080641`, `vm-20261025-090734`,
`vm-20261026-115910`, `-120124`, `-121526` and `-125136`.

**Pipes outside the exhaust sections (#65).** Of the 37 cars missed in
the original survey, 29 had no `exhaust*` section and eight had no
accepted opening. The F40's three outlets are chrome tubes in `bumperRa`
at x −0.08, 0 and +0.08 m. The box map put smoke on either side of the
plate. This led to the fallback search in `exhaust.find_pipes`, which
checks connected trim and chrome pieces for tube walls and rejects lamp
bezels. The angular tests and body profile are documented under #529 below.

Survey (`dsff exhaust survey` of `out/build/work`, master against this
change): tipless cars 37 to 17, every other car's tips as before. The 20 cars
(contact sheet: rear, rear three-quarter and side renders of the Forza body
with the openings marked, `out/e65/sheet/`): rear pipes on the F40 (3
markers, host 225 has 2), 360 and 360 Challenge (4), Corvette 60 (bumper
ends; host 161 has no exhaust marker, #64), Genesis Coupe RMR, Exige 240,
Speedster (two stacked in the centre), R390 (bumper corners), R390 GT1,
Speed 8, RAV4 Sport; side exits under the doors on the Cerbera (4), Astra V8,
C5-R, both Fairlady Z race cars, C-Class DTM (one, right), Esperante GTLM and
both 908s (ahead of the rear wheels; not checked against photos). Ruled out by
the length and side-height limits on the first contact sheet: a 3 x 2 cm
chrome ring by the R390's badge (0.6 cm long), the Esperante's front-fender
vents (47% up the body), two 1.4 cm `matte_colors` rings on the 908 11's tail.
Still tipless, no tube found (not looked into car by car): Viper SRT-10,
SLR, Continental, TT-R, CC8, HKS, Eliminator, Skyline 03, LMP 03 and 905, and
of the 8 with unaccepted exhaust sections all but the RAV4 (Leaf, CT200h, R15
TDI, Sagaris, Corvette Stingray 67, Kenworth, tour bus). They keep the
box-mapped host markers.

**Copied markers and the tree fields (issue #273).** `insert_marker` copied
the record whole, so under a hinged rear bumper (role 36) whose last leaf was
the marker, both the old leaf and the copy popped the hinge (0, 1, 1); vanilla
writes (0, 0, 0) on a leaf before the last. `insert_marker` and
`remove_marker` now write +0x0C bit 0 and +0x16/+0x18 again from
`damage._tree_fields` on every record that followed them (`exhaust._retree`,
as `damage.move_subtree` does). AUD_R8_08 (host 139): `upvh lint` failed on
record 71 in master's build, passes now; inserting and then removing a copy
gives back the host's bytes (hosts 139, 214, 127, 225).

**Roster measurements (#529, 2026-12-16, confirmed-static).** The original
opening rules counted bends and fittings as outlets. The fallback pipe
search also used a fixed depth for lamp bezels and a fixed distance from
the centre line for side exits. These are choices among Forza meshes.
The marker format and the game's four slots are unchanged.

Baseline `9f477464`, local run `out/529/`. Enumerate the main carbin under
each cached FH1 and FM4 media folder and load its vanilla body with
`forza2dsf.load_car`. That gives the 573 disc and 148 DLC entries plus
FM4's second copy of `NIS_370Z_10`. Measure each section at its finest
LOD in DSF space with `Placement(0, 0)`. Replay both detectors with the
721 placements and host marker counts from the build's work reports
as well, since a translation before the 1 mm weld can change connectivity.
Both comparisons change the same nine cars.

For openings, record every box returned by `_openings`, including failed
side attempts. Keep the original overlap order. Of 2,136 connected
pieces, 2,162 flow attempts gave 2,263 boxes and 1,616 survived overlap
and direction selection. For pipes, split each trim and chrome subsection
separately and measure every nondegenerate piece along both axes, even on
bodies whose exhaust sections suffice. Excluding wheel and interior sections,
undercarriage and weatherstrip leaves 86,879 pieces. Of the 46 bodies that
actually need the fallback, 35 have no exhaust mesh and 11 have no accepted
opening. They contribute 5,223 pieces. Of these bodies, 26 recover tips.
The other 20 still have none.

Baseline distributions (`summary.log`, `depth.log`, `shadow.log`). Distances
in mm. Lamp distance is the nearest axial distance to a glass or light
triangle centre projected inside the piece, finite on 72,797 of 173,758
axis tests. The body distance for a rear pipe spans all x in its height
window, while a rear opening uses nearby x only.

| Population and property | Min | Median | p90 | Max |
| --- | ---: | ---: | ---: | ---: |
| Pieces, absolute x of centre | 0 | 453.2 | 738.9 | 1,164.6 |
| Pieces, side / rear gap | 0 / 0 | 303.5 / 88.6 | 661.7 / 1,294.2 | 1,152.9 / 7,900.4 |
| Triangle nearest depth (225,467) | 0 | 15.4 | 211.0 | 3,037.2 |
| Corners of triangles in the end band (442,650) | 0 | 12.0 | 138.5 | 838.4 |
| Opening larger / smaller side | 7.8 / 0 | 88.8 / 73.7 | 238.4 / 113.5 | 2,587.4 / 230.4 |
| Opening box depth / body gap | 0 / 0 | 58.2 / 65.5 | 112.7 / 312.6 | 120.0 / 7,900.4 |
| Kept boxes, gap beyond the nearest | 0 | 0 | 30.8 | 2,648.5 |
| Rear tips, stagger from rearmost | 0 | 0 | 12.3 | 145.4 |
| Tips, width / height ratio | 0.355 | 1.025 | 2.055 | 10.842 |
| Trim, smaller / larger side | 0 / 0.1 | 53.0 / 158.2 | 330.9 / 1,041.6 | 2,500.1 / 13,715 |
| Trim, axial length | 0 | 111.7 | 1,018.1 | 13,715 |
| Trim, centre height / body height from floor | 0.00004 | 0.440 | 0.742 | 1.000 |
| Trim, wall area fraction / occupied sectors | 0 / 0 | 0.699 / 3 | 1 / 7 | 1 / 12 |
| Trim, side / rear gap | 0 / 0 | 176.2 / 2,507.3 | 607.5 / 4,368.7 | 1,236.1 / 13,848.7 |
| Trim, projected lamp distance | 0 | 31.8 | 1,661.6 | 13,739.2 |

**Selection.** To see which observations can affect a decision, omit one
test at a time and inspect the candidates passing the others. The gaps
apply only to these candidates. The opening measurements
below use the first pass before resolving mixed directions. The pipe gaps
use the 46 fallback bodies (`more.log`, `post.log`).

* The smaller fittings reach 23.37 mm across. The next opening is 33.68 mm
  (the Beetle's two small tailpipes). Use 30 mm on the larger dimension.
  The flat piece at 3.69 mm and next thickness at 19.11 mm bracket 10 mm.
  Keep the 450 mm upper limit between 441.24 and 484.96 mm.
* Rear stagger runs to 62.08 mm on the four-tip FF. The next group starts
  at 97.90 mm with an attachment and includes bends and bumper faces.
  Use 80 mm. Retain the independent 150 mm extra body inset and 1 m
  absolute inset. Baseline brackets were 146.20–158.95 and 920.17–1,048.22 mm.
  Dropping relative inset after the other changes adds recessed ends on the
  F-350 and SVT Raptor even with the stagger check.
* A piece crossing x = 0 has no unique outward side. Among pieces nearer
  the side and within 80 mm, three centred pieces have centres within
  0.007 mm of zero. All 213 others clear the centre line by at least
  248 mm even at their inner edge. Use the edges instead of a 100 mm
  centre cutoff. Only three cars have both side and rear tips. In all
  three the rear view and underside show rear mouths and side walls.
  Recut the pieces along -z in this case. Simply discarding the side
  candidates would lose one of the 911 Turbo's two rear pipes.
* Trim tubes need both dimensions across the flow (10.27–35.49 mm
  gap for the smaller one, use the same 30 mm). The larger dimension
  brackets 250 mm at 202.52–316.53 mm (baseline leave-one-out). Wall
  triangles must account for more area than the rest of the piece
  combined. Under the shipped 10 mm axial minimum, two 14.378 mm
  `PEU_10_908_11` trunk pieces pass every other test and reach 40.75%
  wall area (19.73% under the old 15 mm minimum), while the 69 accepted
  pieces start at 56.77%, leaving a 40.75–56.77% gap around the 50%
  majority rule. With these tests the short rings end at 5.43 mm and
  tubes start at 15.22 mm, so the 10 mm thickness check also suffices
  along the axis. With the old tests that interval was only
  14.38–15.22 mm.
* Rear pieces lie in the lower half (baseline 35.78–51.53% gap), side
  pieces in the lower quarter (20.88–26.72%). A rear end within 300 mm
  separates 253.28 from 3,079.95 mm on the 46 fallback bodies (baseline
  leave-one-out; 278.43 from 355.86 mm across the other bodies). All 19 lamp rejections have a lamp or glass triangle
  centre inside the actual three-dimensional box. The greatest axial
  distance is 55.27 mm, the greatest fraction of half-length 0.998.
  None of the 69 accepted pieces contains one. Drop the 150 mm search.
  Forza's section and technique names exclude the cabin, wheels, door
  seals and suspension. Including undercarriage alone would admit eight
  side pieces under the new tests.
* Still fitted under #529. Within 1 mm of the 40 mm depth are 1,594 triangle
  ends, and within 1 mm of 120 mm are 805 band corners. Body vertices
  straddle both 100 and 200 mm windows by less than 0.001 mm. Side gaps
  straddle 80 mm at 79.47 and 82.45 mm. Twin ratios straddle 1.8 at
  1.7952 and 1.8010. There is no clean geometric separation here.
  On the fallback bodies 494 of 10,446 axis tests cover at least ten
  sectors. Both nine and ten occur among otherwise passing pieces.
  The tenth sector's share jumps from 1.40 to 2.25% there, but only
  1.92 to 2.01% on rear controls. The 12 directions and wall angle
  remain unproved. Of 334,086 normal components on fallback pieces
  in the original height band, 276 are within 0.001 of the 0.5 cutoff.

**Review.** Across the 721 roster placements, 1,456 openings become
1,439 and 1,494 tip-based marker targets become 1,482. The additional
FM4 370Z keeps its two tips. Per-car counts for 0/1/2/3/4/10 tips go
from 20/176/410/6/108/1 to 20/178/413/5/105/0. The 44 rear and 25 side
fallback pieces stay the same. The two marker sheets in `out/529/`
project the old and new targets over identical Forza renders.

| Car | Tips | What the views show |
| --- | --- | --- |
| AH_3000_65 | 4 → 2 | Two bends below the outlets removed |
| DOD_ShelbyOmniGLHS_86 | 2 → 1 | Fitting removed, remaining marker high on the downturned lip (#684) |
| FER_250TestaRossa_57 | 10 → 4 | Four markers now at the four rear mouths, clear of the sill pipes |
| JOS_JT1_10 | 3 → 2 | Two top outlets, no split marker on the deck between them |
| LIN_Continental_62 | 4 → 2 | Rear ends only, clear of the sides of the pipes |
| POR_045_GT3RSR_11, POR_17_911GT3RSR_11 | 4 → 2 each | Centre pair only, clear of the painted bumper |
| POR_911Turbo_82 | 2 → 2 | Outer marker moves from a side wall to the second rear mouth |
| SUB_S204_06 | 2 → 1 | Small fitting alongside the single mouth removed |

**Open-rim plane refinement (#684, 2026-12-18, confirmed-static).** The box rule
above put each tip's centre at the midpoint of the opening box's cross-section
at the furthest coordinate along the cardinal flow (`BACK` or `±x`), which
included the pipe bend behind a downturned or angled outlet. On FM4
`DOD_ShelbyOmniGLHS_86` the marker sat at `(0.3915, 0.0643, -1.9270)` with flow
straight back, above the rearmost lip (`y = 0.0579`), while the actual open rim
centred at `(0.3909, 0.0444, -1.8942)` facing `(0.0, -0.925, -0.380)` (67.7°
downward).

Each surviving opening is now refined from its connected piece's physical rim
loop without relying on material names: flood-fill triangles across non-convex
manifold edges (`RIM_DIHEDRAL = 0.02`, ~1.1°) to find concave inner cavities
(cones, recessed caps, inner sleeves; boundary loops oriented by Stokes vector
area `+A`) plus uncapped open boundaries (sign `-A`). Valid rim loops for an
opening's band must be closed, share vertices with its outer `DEPTH` band,
reach within `DEPTH` of the outermost end with centre within `BOX_DEPTH`, have
open air along `+normal` (ray-clear past `RIM_RAY_CLEAR = 5 mm`, rejecting inner
barrel walls facing the opposite wall), fit pipe dimensions (`MIN_THICK`,
`MIN_SIZE`..`MAX_SIZE`), have cavity depth `>= max(MIN_THICK, 0.05 * max_span)`
(shallow side-wall strips end at `0.043`, real mouths start at `0.053` on
`MER_1_CClass_11`), satisfy `max(normal . nominal, -normal_y) >= 0.2` (roster
gap `0.065` to `0.322` on `GMC_YukonXL_01`, rejecting perpendicular wall/sill
cuts), and be planar (`sv2 / sv0 <= 0.10`, real rims end at `0.0768`). Sibling
barrels of one multi-barrel opening with area `>= 0.25 * max_area` (stray
slivers `<= 0.061`, real siblings `>= 0.265`) and parallel normals (`dot >= 0.9`)
combine by area weight; a Siamese housing with a comparable non-planar sibling
(`dot >= 0.5`, e.g. `MER_S65AMG_12`) keeps the full opening box. Opening size is
measured in the rim plane so downturned single pipes are not split as twins.

Across all 722 cached models (702 with tips, 1,436 tips, zero tip-count
changes), 509 cars move by more than 1 mm or 1° (329 by >10 mm, 72 by >10 mm in
y, 112 tilt >30°, 47 tilt >45°). Largest vertical/3D fixes include
`HUM_H1Alpha_06` (`-108.5 mm` y, 90.0° down), `GMC_Typhoon_93` (`-52.3 mm` y,
81.9° down-and-out, also drops false twin split), `PON_FirebirdTransAm_77`
(`-53.1 mm` y, 78.7° down), `KIA_Ceed_11` (`-42.1 mm`, 74.9°), `FOR_Fairlane_64`
(`-38.0 mm`, 86.3°), `FOR_MustangBOSS429_70` (`-35.5 mm`, 73.8°, single-material
pipe), `CIT_DS4_11` (`-34.1 mm`, 88.0°), `FOR_MustangKingCobra_78` (`-32.6 mm`,
90.0°), and `DOD_ShelbyOmniGLHS_86` (`-19.9 mm` y, 67.7° down).



**Window-free body profile, angular tube rules and circle-packing twin ratio (#529, 2026-12-21, confirmed-static).**
Surveyed all 723 cached FH1/FM4 models (178 FH1 + 545 FM4) after #684 open-rim refinement to resolve eight of the ten remaining fitted constants:

* **Body windows removed (`BODY_WINDOW`, `HORIZONTAL_WINDOW`):** replacing the padded vertex point-cloud filter with 2D AABB overlap against lower-half body triangles (`t_lo[:, 1] <= (floor + top) / 2`, excluding rear wings and door mirrors while spanning large bumper/sill triangles across the piece's own `[lo, hi]` extent) eliminates both window constants. Across all 723 models, 722 are unchanged at 80 mm `SIDE_GAP` and all 723 are unchanged at 90 mm `SIDE_GAP`.
* **Side-exit inset (`SIDE_GAP = 0.09` m):** under the window-free lower-half triangle profile, fallback side pipes end at `63.30 mm` (`NIS_3_FairladyZ_03` / `NIS_46_FairladyZ_05`) and the next inner piece starts at `149.80 mm` (an `86.5 mm` gap). In `_outward`, real side exits reach `81.80 mm` (`FOR_SVTRaptor_12` second side pipe), `TVR_Sagaris_05`'s recessed rear-corner side pipes sit at `99.00` and `101.24 mm`, and false inner sill brackets start at `105.73 mm` (`SHE_CobraDaytona_65`). `0.09 m` sits in both the `81.80–99.00 mm` (`_outward`) and `63.30–149.80 mm` (`find_pipes`) gaps with zero regressions (`TVR_Sagaris_05` stays a miss).
* **Fallback tube walls and enclosure (`PIPE_WALL`, `PIPE_MEAN_WALL`, `PIPE_MAX_GAP`):** replaces the fitted `0.5` wall threshold and 12-sector histogram (`PIPE_SECTORS`, `PIPE_SECTOR_SHARE`, `PIPE_SECTORS_MISSED`) on the 47 fallback bodies:
  * Wall triangles: `|n · axis| < sqrt(0.5)` (`45°`, exact geometric boundary between radial walls and axial end faces), with wall majority `> 50%`.
  * Cylindrical wall mean (`PIPE_MEAN_WALL = 0.5`, `cos 60°`): area-weighted mean `|n · axis|` over wall triangles separates all real tubes (`<= 0.426`, `OPE_5_AstraV8_03`; flared side exits `AUD_8_TTR_04` `0.372`, `NIS_12_Skyline_03` `0.382`) from 45° cones and countersunk fasteners (`>= 0.504`; `MER_1_CClass_11` `trunk/frame` at `0.597`).
  * Angular enclosure (`PIPE_MAX_GAP = pi / 4` = `45°`): largest empty angular gap between radial wall normals around the axis. Real round/flared tubes end at `36.47°` (`HYU_VelosterRMR_11`), leaving a `10°` gap to `46.39°` (`FER_360_99` outer surround; `46.58°` `BEN_Continental_04` wide oval; `49.24°` `HYU_GenesisCoupeRMR_10` false `body/frame` struts; `70.74°` `LEX_CT200h_11` bumper frame; `>= 89.22°` rectangular boxes/rails).
* **Twin-opening aspect (`TWIN_ASPECT = 2.0`):** exact geometric packing of two tangent circular pipes of diameter `h` side by side (`width >= 2h`) so quarter-width splits place two non-overlapping plumes inside the mouth. Across all 723 models, all ten distinct cars in `[1.8, 2.0)` are single oval/trapezoid/hexagonal outlets (or the F40's single outer oval pipe); four have 2-marker hosts and drop their spurious split (`2 → 1`).
* **Still fitted (`DEPTH = 0.04`, `BOX_DEPTH = 0.12`):** decision-level sweeps across all 723 models confirm `DEPTH` has no clean gap (`38 mm` adds a piece on `SHE_Cobra427_65`, `42 mm` flips `AUD_2_R15TDI_09`, `MAS_300S_57` and `MIT_FTO_98`, and unrefined box tips drift continuously). `BOX_DEPTH` has an 18 mm zero-diff plateau (`110–120 mm`; `105 mm` drops `CHE_ImpalaSS_96` and shifts Vipers, `125 mm` recovers `CHE_ImpalaSS_96`'s second pipe, `135 mm` merges `HOL_*_CommodoreVE_11`), coupled to `DEPTH` for the 99 unrefined tips without planar rim loops. Both keep `TODO(fit, #529)`.

Across all 723 cached models (`exhaust_mounts._bands` matches `find_tips` on 723/723), tips per car `0/1/2/3/4` move from `20/181/412/6/104` (1,439 tips) to `18/181/413/7/104` (1,444 tips). Exactly seven cars change markers (all visually reviewed):

| Car | Tips / markers | What the views show |
| --- | --- | --- |
| `fm4/AUD_8_TTR_04` | `0 → 2` tips (`0 → 2` markers) | Both chrome side-exit exhausts ahead of the rear wheels recovered |
| `fm4/NIS_12_Skyline_03` | `0 → 2` tips (`0 → 2` markers) | Both side-exit exhausts behind the front wheels recovered |
| `fm4/BEN_7_Speed8_03` | `2 → 3` tips (`2 → 3` markers) | Missing right tailpipe recovered (existing centre diffuser socket at `x = 0` stays) |
| `fm4/FOR_TransitSSV_11` | `1` tip (`2 → 1` markers) | Single oval tailpipe (`1.867`) no longer split |
| `fm4/LAM_MurcielagoLP640_07` | `1` tip (`2 → 1` markers) | Single centre hexagonal outlet (`1.911`) no longer split |
| `fm4/REN_MeganeRS250_10` | `1` tip (`2 → 1` markers) | Single centre trapezoid outlet (`1.993`) no longer split |
| `fm4/SEA_LeonCupra_07` | `1` tip (`2 → 1` markers) | Single oval tailpipe (`1.839`) no longer split |

**Downturned cavities at the end of a piece (#529, 2026-12-26, confirmed-static).**

The 40 mm triangle cut and 120 mm corner cut act before rim refinement.
In a rear view a downward-facing circle projects to an ellipse of height
`diameter * abs(normal.z)` when its tilt is about x. A vertical outlet can
therefore fail the 10 mm thickness test even if the bore is wide open.
On FM4 `CHE_ImpalaSS_96` at `Placement(0, 0)`, the two old boxes are
26.0 and 3.7 mm high. The two cavity rims span 47 by 87 mm each, face
approximately (0, -0.996, -0.084) and have 30.7 and 34.3 mm of recess.
The second outlet should give a marker at (+0.6396, +0.0807, -2.6166) m
in addition to the existing one at (-0.6551, +0.0867, -2.6284).

For each nominal flow, identify physically eligible loops on the connected
piece before cutting it. Apply the #684 direction, ray, size and depth
tests in the rim plane. Require exactly one candidate including any open
or nonplanar competitors. Take it directly only if it is a planar concave
cavity and down is its closest cardinal direction
(`-ny > max(abs(nx), abs(nz))`). Every vertex maximising the nominal
projection on the whole piece must belong to that rim by welded ID.
This last check stops a recess behind a protruding bend or fitting from
claiming the end. Use the actual lip for overlap and its incident triangles
for damage ownership. Keep the nominal end for stagger and the existing
Stokes centroid, normal and in-plane dimensions for the marker. Neither
fitted distance participates in this path. The earlier sweep still gives
no separation for ambiguous branches and boxes, so those keep both cuts.

**Source checks.** `CarPartPositions` contains only IDs 0–9 on FH1 (1,760
rows), merged FM4 (6,790) and FH4 (3,543). The paired lights, steering,
wheel positions and driver anchor are described in [marker roles](marker-roles.md)
and [cockpit](cockpit.md). The ten rows of ordinal 424 agree across the
three databases. `List_UpgradeEngineExhaust` describes upgrades and
`BackfireLevels.ExhaustLevel` describes a level. Neither supplies an outlet
coordinate. On FH4 `MAZ_RX7_97` an identity-transform Chassis attachment
on `<root>` selects `exhaust_a.modelbin`. One `boneExhaustR_001` carries
both mouths, with centres 82 mm apart. A part or bone count would lose one.

**Roster replay against `38461568`.** Local runs `out/xbfinal.jsonl`,
`out/pcfinal.jsonl`, `out/positions.log` and `out/binds.log`. Use the main
carbin in each cached directory (170 FH1, 552 FM4, including both copies of
the 370Z), `load_car` stock sections and `Placement(0, 0)`. For FH4 use
the 759 scenes with exterior-group Dash and Floor, stock exterior modelbin
positions, indices, attachment and bone transforms, material roles, the
finest exterior LOD per section and stock axle rake. This is a geometry
replay, without texture baking, cockpit-only draws or the final build's
translation. Compare centres in x order at full precision and count the
first four per car as in `hierarchy_gen._detect_exhausts`. These are static
marker targets. No in-game effects were sampled.

| Source | Cars by tip count 0 / 1 / 2 / 3 / 4 / >4 | Tips | Marker targets | Direct mouths / cars |
| --- | --- | ---: | ---: | ---: |
| FH1 + FM4 before | 18 / 181 / 413 / 6 / 104 / 0 | 1,441 | 1,441 | 0 / 0 |
| FH1 + FM4 after | 18 / 180 / 414 / 6 / 104 / 0 | 1,442 | 1,442 | 13 / 9 |
| FH4 before and after | 109 / 164 / 337 / 8 / 132 / 9 | 1,459 | 1,426 | 0 / 0 → 1 / 1 |

All 1,481 replays completed without errors. Only the Impala changes count.
No retained marker moves over 5 mm. Its overlay from below
(`out/fm4_CHE_ImpalaSS_96.jpg`) shows each marker centred on a different
recess. The other direct cases are the FH1 Mustang BOSS 429, FM4 Cygnet,
Nova SS, Fairlane, Pinto, CR-Z, Hornet and Fox, and FH4 Hilux Arctic.
Reading all 150 vanilla UPVHs again gives 13 / 33 / 80 / 0 / 24 cars
with 0 / 1 / 2 / 3 / 4 role-77 markers, 289 in total.

* Across detected openings after the change, width and height in mm
  (minimum / median / maximum, rounded from the tip report) are
  22 / 74 / 423 and 19 / 70 / 202 on Xbox, 17 / 74 / 432 and
  13 / 70 / 338 on FH4. Dominant absolute normal components z / x / y
  number 1,215 / 163 / 64 and 1,225 / 170 / 64 respectively. These
  counts include fallback boxes and do not establish correctness of
  every detected outlet.
* For planar cavity candidates passing the physical tests and touching
  selected source triangles, maximum inward depth per cavity along its
  normal is 10.0 / 82.9 / 456.1 mm (1,371 Xbox observations) and
  10.0 / 81.6 / 486.3 mm (1,256 FH4). Compare incident triangles by
  sign of face normal dotted with radial offset from the bore axis.
  Mean [vertex AO](forza-materials.md) is lower on the inward-facing
  triangles in 919 of 1,136 comparable Xbox pairs and higher in 217.
  For FH4, mean RGB of available constant material swatches is lower
  inside in 72 of 211 comparable pairs, equal in 129 and higher in 10.
  Swatches omit texture samples. Neither measurement reliably identifies
  a mouth, so no darkness cutoff is used.
* 767 FH4 exterior attachments with exhaust in the path or kind on 741
  cars bind to `<root>` with zero translation. 727 cars have scene
  `boneExhaust*` bones in the [GR2 skeleton](fh4-skeleton.md). Applying
  stock rake to their bind origins and measuring to the nearest reported
  outlet on the 636 cars with both gives a median 289 mm (1,557 bones).
  Only two origins are within 5 mm. No car has both a matching nonzero
  count and every origin within 5 mm. Named `exhaustHole` slots occur on
  216 cars and identify surfaces. On 20 cars a centre bore is named but
  no tip is detected because `exhaustc` reaches the body section. See
  [#1179](https://github.com/xob0t/driversf-forza/issues/1179). The
  importer and the broader box and multi-branch problem remain open.

**Rim overlap and exits outside the rear and side cuts (#1257, 2026-12-27, confirmed-static).**

The box cut and the mouth answer different questions. On FH4
`LEX_LFA_10` the lower band spans x = ±49 mm and y = 139–235 mm. Both
upper bands reach down to 224 mm. Their box corners overlap, but the
projected rim polygons are disjoint. On `FUN_F9_18` one band contains
two parallel rims centred at x = ±32 mm. An area average across both
puts the marker between the bores.

* Run the #684 fitting and sibling tests before occlusion, still requiring
  a pipe-sized band. For parallel siblings, project into the plane normal
  to the sum of their area vectors. Two convex hulls overlap in area if
  their intervals overlap strictly on every edge normal of both hulls.
  Combine only connected components of this relation. A split component
  takes its own incident triangles for damage binding. Concentric rings
  still give one centre. A sibling pair already separated in this plane
  can project onto itself in a cardinal view.
* For occlusion, keep the outermost-first order and compare hulls in
  x/y or z/y. Retain the band overlap test because a broken loop can
  touch two separate cuts (FM4 RX-7 Spirit R). If the sibling guard
  keeps a box, a fitting outline can still give its footprint (Zonda
  Cinque). A partial patch missing the box axis cannot bound the
  opening represented by that box (Minor Traveller). Use the rectangle
  there and on bands without rims.
* A planar cavity within the existing relative reach can replace an
  overlapping empty shroud. Require no fitting rim at all on the shroud.
  Restore it if every replacement fails the final cuts. On the Cayenne
  the recessed outer tubes end 163 mm ahead of the rearmost boxes and
  fail rear stagger. The four exterior tips survive. The LEGO F40's
  489 mm frame fails the size test and the three bores behind it survive.
* With at least one resolved rim, reject empty fittings except a missing
  L/R counterpart. Reflect x between opposite sides and require the
  centres to agree within the rimmed opening's larger dimension. A box
  crossing x = 0 has no distinct side. Preserve ambiguous fitting loops.
  Reject open ends facing against every selected cavity. On the 600LT
  the open ends face (0, −0.898, −0.439) and both cavities face about
  (0, 0.828, −0.560), giving a negative dot product.
* FH4 Impala lip vertices end 1.747 mm short of both bevels. Replace
  the exact extreme-vertex test above with the existing `DEPTH` reach
  test. Both cavity normals have y = −0.996. This reuses a fitted cut
  under #529. No new distance or angular cutoff was introduced.
* Only when the named geometry gives no result, check planar physical
  mouths without requiring a rear or side direction. Keep the forward,
  visibility, dimension and depth tests. An open boundary must reach
  the piece end along its normal. Apply relative inset before preferring
  cavities. The Pro2's two open ends have a 2.05 m gap and its engine-bay
  cavity a 2.36 m gap. With open ends alone, a mirrored pair of inward
  transverse inlets on pipe-sized runs identifies the axis to recut
  outwards. On the FH1 Sagaris this moves the measurement from the
  muffler joints at x = ±302 mm to the exterior at −795 and +792 mm.
  Trim tubes found by `find_pipes` never take this fallback.

**Replay against `b94b26dc`.** Use `fh4 stock --all`, `read_car` with the
database axle layout and stock rake, or `load_car` for each cached Xbox
main carbin. Compare `Placement(0, 0)` on the same sections, LODs, vertices
and indices before and after. Local evidence in `out/1257/` includes
`before.jsonl`, `after.jsonl` and the `v5-*.jpg` projections. Targets count
the first four as in `hierarchy_gen._detect_exhausts`.

| Source | Cars with 0 / 1 / 2 / 3 / 4 / >4 tips | Tips | Targets |
| --- | --- | ---: | ---: |
| FH4 before | 40 / 194 / 360 / 14 / 140 / 11 | 1,596 | 1,560 |
| FH4 after | 17 / 205 / 369 / 12 / 147 / 9 | 1,627 | 1,603 |
| Xbox before | 18 / 180 / 413 / 6 / 104 / 0 | 1,440 | 1,440 |
| Xbox after | 12 / 173 / 411 / 7 / 116 / 2 | 1,492 | 1,488 |

The ordered marker bytes from `_bands` agree with `_entry(find_tips(...))`
per tip on 759/759 FH4 and 721/721 Xbox cars, each with source triangles.
All 12 FH4 cars without exhaust locators and all 12 Xbox negative controls
remain empty. Positions change on 66 FH4 cars (59 counts) and 33 Xbox
cars (all counts). Another 25 FH4 and 27 Xbox cars change band triangle
counts alone. The five-car paired build changes only FH1 Firebird Trans
Am 1977, two role-77 records to four, with no changed drawn regions.

**Limits from the projections.** The LP7004 family still selects one
bezel. Its outer piece has a fitting cavity (planarity 0.1816, recess
91.8 mm on the base car), so the empty-shroud exception cannot apply.
The 3-Eleven's two small bores sit behind the band. The Divo and 2JetZ
retain five candidates. The F-150 Trophy Truck cavities have planarity
0.186 and 0.197. The 232 240SX's upward boundaries fall 137–138 mm short
of the extremes along their normals. Neither car yields a tip.

On FH4 the A6GCS loses a lower outlet whose loop faces forward
(`nz = 0.413`). The 300S still misses the upper pipe, the Bone Shaker
loses the front pair (`nz = 0.105`) and keeps an inlet, and the Double
Cab keeps a bend at x = 649 mm instead of the lip at 730 mm. The 8CTF
gains another joint. The AMG GT R variants retain one centre point.
These cases and the four-marker limit on larger layouts remain open.
No particle playback was tested.

**Open boundaries and downturned lips (#529 Part 2, 2026-12-27, confirmed-static).**

Two reach tests can use the mesh directly. They previously shared the
40 mm triangle cut with the fallback boxes.

* In `_physical_exits`, compare the furthest raw corner of the piece with
  the furthest welded rim point along the open boundary's unit normal
  `n`. The rounded key in `_welded` specifies a Cartesian cell of side
  `WELD`. Its mean stays in that cell. A corner and its mean can differ
  by at most `WELD` on each axis, so the support of the difference box
  along `n` is `WELD * (abs(nx) + abs(ny) + abs(nz))`. Reject a larger
  protrusion. This bound applies only to open boundaries. A cavity can
  have a real outer lip beyond the bore.
* For a unique downturned cavity, project the welded positions from
  `_piece_vpos` onto the nominal rear or side flow. Start at **all** rim
  vertices attaining the rim maximum. Follow triangle edges in either
  direction that does not decrease the projection. Require **every**
  vertex attaining the whole piece maximum to be reachable. Compare
  values from the same projection table exactly, including ties. This
  admits multi-edge bevels and rejects a recessed bend if reaching an
  extreme requires reversing. An uninterrupted monotone extension also
  passes, regardless of length. The synthetic two-branch test accepts
  a 60 mm extension but rejects a 10 mm one behind a 5 mm reversal.

**Ties under translation.** Summing identical coordinates and dividing
by the number of incident corners can change a coordinate by one ULP.
Different vertex degrees can then turn a level edge into a reversal or
remove a tied extreme. For reach, `_piece_vpos` takes the common value
on each axis where the welded corners have equal minimum and maximum.
Other axes keep the mean. Nominal flow selects a single signed coordinate,
so this preserves raw ties without a tolerance. Keep the original means
for measuring rims. Changing them there too moves the FH4 H1 Alpha's
marker x from 0.8228372370394826 to 0.8228372370394827 m.

With `Placement(0, dz)`, the previous averaging rejected a level edge
at `dz = -0.30` m (three versus two corners) and missed an unreachable
tied end at `-0.29` m (three versus one). Both synthetic cases now agree
with their geometry. On FM4 `HYU_ix20_11` the five- and six-corner
extremes both remain targets at `dz = 0, 0.14, 0.15, 0.23` m. Previously
the six-corner target dropped out at all three nonzero offsets.

**Replay against `c359067c` and `48512ae4`.** Repeat the #1257 stock replay
on the same loaded geometry before and after, initially and again with
the constant-coordinate fix on the newer base. All 116 downturned attempts
(60 Xbox, 56 FH4) pass with exact equality, including the 7.632 mm
bevel on FM4 `HUM_H1Alpha_06` and both FH4 Impala lips. Of 73 open
boundaries, 55 pass. The largest accepted protrusion is 0.007955 mm
(FM4 Dart) and the smallest rejected is 3.528102 mm (FH4 Lotus Eleven).
The Ranger Raptor and Pro2 keep their outlets. The 232 240SX joints
remain 137–138 mm short. Eleven additional candidates fail on FH4
(`AUD_TypeD_39` two, `INT_LoadstarHW_69` six, `LOT_Eleven_56` three).
None changes the selected tips or their damage bindings.

| Stock source | Cars | Full-precision tips before / after | First four packed entries per car before / after | Changed ordered source arrays |
| --- | ---: | ---: | ---: | ---: |
| FH1 + FM4 | 721 | 1,492 / 1,492 | 1,488 / 1,488 | 0 |
| FH4 | 759 | 1,627 / 1,627 | 1,603 / 1,603 | 0 |

No tip field or packed entry changed. All 676,142 ordered source triangle
references agree. The 12 Xbox negative controls and 12 FH4 cars without
stock exhaust locators remain empty.

**FH4 exhaust identity (#1257 Stage 1, confirmed-static).** Two inputs
to the primary search need different exclusions. This corrects the Trim
entry in [Exhaust identity](fh4-import.md#exhaust-identity-1179-confirmed-static).

* On `AST_DB5Bond_64`, `Chassis/exhaustTrim_a.modelbin` is the separate
  Bond gadget. It contributed eight body draws across LODs 1–4 and a
  third tip at x = +266.3 mm. Drop the `exhausttrim` token. Both pipes
  in `Chassis/exhaust_a.modelbin` remain at +385.9 and +476.1 mm. The
  two stock `carLocator_Exhaust` rows have x = +387.5 and +478.2 mm
  after the X flip.
* On `bmw_isetta_62`, `Suspension/suspension_a.modelbin` calls the
  rear shock `ExhaustR_a_LODS0` (material `metal_anodized`). The
  `exhaustr` panel mapping puts it straight into the exhaust section.
  Checking only the mixed-section tag leaves that marker at +14.0 mm.
  Keep suspension draws out of both paths. Use the ordinary body
  section for a suspension draw mapped to exhaust and preserve other
  sections. The single marker now comes from `Chassis/exhaust_a.modelbin`
  at +388.0 mm. Its rearward box still falls 81.4 mm short in x of
  the side-facing stock locator (+469.4 mm). Identifying the chassis
  pipe does not resolve its opening geometry.

Replay `6735d2e5` and the two exclusions with `fh4 stock --all`, the
database axle layout, stock rake and `Placement(0, 0)`. Across 759
players, exhaust draws fall from 9,271 to 9,262, tips from 1,627 to
1,626 and first-four targets from 1,603 to 1,602. The other 757 cars
retain identical draws, full-precision tips and ordered source bands.
On both runs, every `_bands` entry matches the corresponding packed
`find_tips` result and has source triangles. The DB5 loses a 324-triangle
band and keeps both 318-triangle bands. The Isetta replaces 109 shock
triangles with 166 chassis exhaust triangles. Both host-free archives
confirm the predicted role-77 positions. No particle playback was tested.

**Bezel, wall and terminal evidence (#1257 Stage 2, 2026-12-27, confirmed-static).**

The connected band can be a surround, a bracket or the bend upstream
of a smaller mouth. Keep the welded piece that supplied each candidate
through both the initial cut and the rear recut. Use these five checks
without changing the existing size, angle, depth or reach limits.

* **Enclosing bezel.** The LP700-4 surround has a real 91.8 mm recess
  but its fitting loop has planarity 0.1816. Before outermost selection,
  remove a pipe-sized box with only nonplanar cavity evidence if its
  polygon contains the projected centres of separate, recessed fitting
  openings within relative reach. Require distinct pieces, pairwise
  nonoverlap, at least two resolved cavities and clear centre rays
  through the surround. On the FH4 base car three of the four resolve
  to rims. The rightmost survives as a box under the sibling guard.
  Ordinary occlusion, stagger and fitting rejection still apply.
* **Annular wall.** Convex folds split the upper two F9 walls in the
  concavity flood. On an otherwise unmatched band of a piece with a
  planar physical cavity, start at a planar open ring. A single row of
  triangles between two n-vertex rings has 2n faces. Require opposite
  half-edges in the interior, both directed boundary cycles and every
  face normal pointing radially inward. Measure the opposite cycle with
  cavity winding and the strip's own depth. Check its normal against the
  open ring, visibility through the mesh, planarity and the usual mouth,
  band and sibling tests. Each recovered F9 wall has 48 triangles. Each
  lip binds 96 incident triangles at x = ±32, y = 601, z = −2744 mm.
* **Inlet.** On multiple empty boxes facing the same way, retain a unique
  run with a clear planar pipe-sized upstream boundary. The closest
  cardinal direction must oppose the flow. Check depth and the weld-cell
  support bound above. Every competitor must have open boundaries, all
  undersized. The 2JetZ inlet measures 115 × 114 mm while its four
  turbine fittings have openings only 1–5 mm thick. The Ranger T6's
  competing 34 mm openings prevent this inference.
* **Terminal side cavity.** If only empty boxes face one side, search
  all named pieces for a unique planar physical cavity facing that side
  most closely. Its whole piece must stay on that side. Require monotone
  lip reach and a clear centre ray through the entire exhaust. The
  Willys' 24-vertex cavity has side inset 103.31 mm and rear inset
  1.194 m. Both ordinary cuts miss it. The lip at (−680, 238, −553) mm
  is 9.99 mm from the stock locator.
* **Small conical fan.** On a named piece contributing one opening, an
  otherwise physical planar cavity below 30 mm can replace that cut
  when each directed rim edge bounds a triangle to one recessed apex.
  The apex must be behind every lip vertex and belong to exactly those
  faces, all pointing out. Retain thickness, depth, visibility and
  forward checks. Along the closest rear or outward side axis, require
  monotone lip reach and no existing fitting rim reaching that end.
  Reject replacements that overlap or share a bore. Use the lip's
  incident triangles and measured normal, and recompute body inset
  along the new axis. The Isetta has two distinct 18 mm fans 23.39 mm
  apart with side inset 185.91 mm and one locator beyond both. Two
  physical tips add one count mismatch here.

**Stock replay against `0b85c454`.** Same procedure as above, with
case-insensitive FH4 `carLocator_Exhaust*` rows at upgrade levels 0
and 4294967295, X flipped and stock rake applied. Of 1,679 stock
locators, the 90th percentile distance to the nearest tip on nonempty
cars falls from 65.31 to 61.45 mm. Matching counts rise from 682 to
689 of 759. No locator enters selection.

| Source | Cars | Tips before → after | First four per car before → after |
| --- | ---: | ---: | ---: |
| FH4 | 759 | 1,626 → 1,631 | 1,602 → 1,608 |
| FH1 | 170 | 381 → 384 | 381 → 384 |
| FM4 | 551 | 1,111 → 1,111 | 1,107 → 1,107 |
| All | 1,480 | 3,118 → 3,126 | 3,090 → 3,099 |

All 18 changed cars were reviewed in projection. Distances below are
the worst nearest match in mm, locator to tip for the bezel and wall,
tip to locator for the other rules. Xbox has no XML comparison.

| Stock car (FH4 unless marked) | Tips | Before → after, mm |
| --- | ---: | ---: |
| `LAM_LP7004_12`, also FH1 | 1 → 4 | 163.40 → 25.92 |
| `LAM_LP7004WP_12`, `LAM_LP7004_HE_12` | 1 → 4 | 163.29 → 25.95 |
| `FUN_F9_18` | 2 → 4 | 75.56 → 25.30 |
| `HOT_2JetZ_18` | 5 → 1 | 79.06 → 17.65 |
| `LR_SeriesIII_72`, `LR_SeriesIII_HE_72` | 2 → 1 | 94.12 → 37.45 |
| `JEE_WillysMB_45` | 2 → 1 | 703.70 → 9.99 |
| `VW_DoubleCab_61` | 1 → 1 | 111.22 → 6.15 |
| `bmw_isetta_62` | 1 → 2 | 83.37 → 33.41 |
| `MIN_Traveller_65` | 1 → 1 | 8.61 → 9.16 |
| `REL_SupervanIII_72` | 1 → 1 | 28.44 → 30.06 |
| `SUN_Imp_66` | 1 → 1 | 10.30 → 5.31 |
| `VW_KarmannGhia_67`, also FM4 | 2 → 2 | 10.11 → 9.12 |
| FM4 `TOY_Aygo_11` | 1 → 1 | — |
| FM4 `VW_Beetle_66` | 2 → 2 | — |

The other 1,462 cars retain identical full-precision tips, packed bytes
and ordered source bands. Every band has source triangles and agrees
with `_entry(find_tips(...))` in order. No selected rim pair passes
`_same_bore`. All 12 locator-free FH4 and 12 empty Xbox controls stay
empty. The LFA, Zonda Cinque, 600LT, Scout, Manx, F142 and Ranger T6
are unchanged.

Eight paired host-free builds verified the packed role-77 positions.
The four-slot limit combines five tips into four markers on the old
2JetZ and both Ranger builds. The LFA and Ranger chunks are identical.
Direct paired renders of all eight exteriors in the five standard views
agree pixel for pixel. No particle playback was tested. The 300S, Divo,
8CTF, residual locator discrepancies and four-slot limit remain open.

**Still fitted.** Neither game's data supplies the fallback distances.
`_openings` cuts the connected band by triangle maximum (40 mm) and its
box by corner projection (120 mm). `_loop_fits_opening` limits the rim's
outermost point (40 mm) and centre (120 mm) behind that end. The Xbox
plateau above does not survive FH4. The [#529 audit](https://github.com/xob0t/driversf-forza/issues/529#issuecomment-8119461325)
at `263cec72` counted 16,301 triangle ends within 1 mm of the first cut
and 3,588 band corners within 1 mm of the second. Geometry substitutes
changed outputs on 4–497 cars. Keep all four uses under `TODO(fit, #529)`.

**Fitted-rule audit (2026-11-05, updated 2026-12-27).** Classes as in
`wheels.md`, with the roster evidence above for #529 and #684.

| Rule | Class | Note | Issue |
| --- | --- | --- | --- |
| `ROLE` 0x4D, `MAX_MARKERS` 4, `MARKER_TYPE` 3, the flow along the marker's -z, `quaternion` | derived | FUN_0088E310, FUN_00881DD0; vanilla markers (139/289 tilted to rim normal) | |
| `SECTION` (`exhaus*`) | derived | Forza's section names | |
| Nominal flow back or sideways (`BACK`, `_outward`), then open-rim plane centroid and Stokes outward normal (`_rim_loops`, `_choose_rims`) | derived / choice | Stokes vector area on concave-cavity / open-tube rim loops + ray-clear visibility; lower-half body-triangle profile (window-free); roster gaps for `SIDE_GAP`, `RIM_OUTWARD`, `RIM_DEPTH_RATIO`, `RIM_PLANARITY`, `RIM_TWIN_SHARE`; numeric `RIM_DIHEDRAL`, `RIM_RAY_CLEAR`, `RIM_DOT_FLOOR` | #529, #684 |
| Opening size, thickness, relative / absolute body inset, rear stagger, `SIDE_GAP` | choice | Roster gaps above. Recheck mixed flows from the rear and use the piece edges for side eligibility. | #529 |
| Downturned end cavity | derived / choice | Unique physical bore, closest cardinal axis down, nondecreasing welded paths to all piece extremes. Measured in the rim plane. | #529, #1257 |
| Open boundary reach in `_physical_exits` | derived | Support of the weld cell difference box along the rim normal. | #529 |
| `DEPTH`, `BOX_DEPTH` | fitted | Band and corner cuts, outer and centre rim reaches. No separation for box tips and muffler Y-junctions. | #529 |
| `TWIN_ASPECT` (2.0) | derived | Geometric packing of two tangent circles of diameter `h` side by side (`w >= 2h`) | #529 |
| Trim tube dimensions, wall majority, `PIPE_WALL` (`cos 45°`), `PIPE_MEAN_WALL`, `PIPE_MAX_GAP`, height and rear/side position, lamp containment, `PIPE_SKIP_*` | derived / choice | 45° radial/axial wall boundary, roster gaps for cylindrical mean (`0.426–0.504`) and angular enclosure (`36.5–46.4°`), containment in the piece itself and Forza part names | #529 |
| Markers per tip, the twin split at the quarter widths, neighbour merging, outside-in doubling (`targets`, `set_count`) | choice | geometric definitions over Forza's tips and the host's records | |
| No tip: the damage plan's body box map | choice | | |
| `WELD` 1 mm | numeric | | |

### PDL (collision)

`{u32 1, u32 model count, u32 size, u32 0x10}`, then the models. Each model
is `{u32 0x10 + n*0x60, u32 n*0x60, f32 radius, u32 n}` followed by n
primitives of 0x60: a 4x4 matrix, `{u32 0x60, u32 flags (0x900, 0x901), 8
bytes}`, vec4 extents, and more. Records point at models through +0x20. The
root's model (5 primitives) comes last. In 149 vehicles the model count
equals the number of records with a collision offset.

## Engine side

| What | Where | Evidence |
| --- | --- | --- |
| UPVH resource vtable 0x00E39630; slot 2 (FUN_0086C0C0) passes the payload to the vehicle spec manager at `[Engine+0x778]`, vtable +0x48; slot 4 releases it (+0x4C) | FUN_0086C0C0, FUN_0086C110, FUN_0086C160 | confirmed-static |
| MODL resource vtable 0x00DDA2B0 (GetType 0x00493FC0); load FUN_004940C0 → FUN_006A5A70 | | confirmed-static |
| MODL load: offsets become pointers, each part UID is registered in a global table (FUN_00494390 at 0x0113A1F8, 85,000 buckets), each LOD's submodel UIDs go into the global fix-up queue at 0x0186A6B8 (count 0x0188A6B8) | FUN_006A52B0, FUN_006A58F0 | confirmed-static |
| MODL LOD: if the first per-submodel u32 has bit 0 clear, submodels whose material reports 1 for property DAT_00F3FFB4 are sorted to the front | FUN_006A58F0 | confirmed-static; meaning hypothesis |
| DRSP loader: seven passes in tag order TEXC, GPCH, MACO, SBMC, VXCK, IXCK, MDID | FUN_00BBB8E0 | confirmed-static |
| SBBH v3/v4 parse: two vertex stream UIDs (+0x10, +0x18; the second is 0 in all 43,790 vanilla SBBHs), base vertex, first index, index count / 3, +0x40 copied into the submodel | FUN_00BB9990, FUN_00BB9A60 | confirmed-static |
| Submodel objects live in a UID hash table (0x3AA5 buckets) | FUN_00BBBE40 | confirmed-static |
| MDID is copied as a plain array of `size / 8` UIDs | FUN_00BB9F00 | confirmed-static |
| UPVH record walk builds reverse index-to-record lookup maps on the vehicle spec for markers (`+0x4554`), rigid bodies (`+0x46D4`), and hinges (`+0x4754`), and skips any subtree whose `+0x0C` dword is 0. Across all 150 vanilla hierarchies, all 11 record-index fields (`slot`, `model`, `body`, `hinge`, `mirror`, `marker`, `seat`, `light`, `lod_link`, `attachment`, `wheel`) are monotonic in record preorder; renumbering part `slot`/`model` with preorder `bodies`/`mirrors` and reverse-preorder PDL while preserving `hinges`/`markers`/`seats`/`lod_links`/`wheels` indices passes `forceOpenPanels`, `removeAllPanels`, and wheel/hub spin in game (`vm2-20261221-075801` vs `vm2-20261221-080148`, #269) | FUN_0088E310 | confirmed-static and confirmed-runtime |

Not traced yet: what the spec manager does with UPVH, and how it links
records to MODL parts at runtime. The data side says it goes by UID. The
interior and exterior are linked through the LOD-link table.

## Rules for converted cars

1. Every new resource and part UID must have byte 7 below 0x80. Copy the
   vanilla shape, as `forza2dsf.Builder.new_uid` and
   `clone_vehicle.vanilla_like_uid` do: `[counter<<4] 0x12 [counter>>4]`,
   a per-builder 4-byte prefix with byte 6's top bit clear, then byte 7 =
   0x2D (confirmed-runtime, runs `20261022-004457`, `-004637`). Uniqueness
   comes from the prefix, and `upvh.py lint` checks it (rule 5). An earlier
   rule here, a high byte of 0x2E or more with arbitrary bytes 0..6, crashed
   too according to `new_uid`'s docstring (no run folder recorded).
2. Keep the full entry's TEXC and MACO, or at least the material and
   texture the interior and exterior take from it.
3. Keep every MODL part record, in all three entries. UPVH refers to
   kind-0 parts by record UID and to kind-1/2 parts through the LOD links,
   so when part UIDs change, the UPVH fields that hold them must change too
   (`clone_vehicle.remap_upvh_parts`).
4. The host's SBMC, VXCK and IXCK can go.
5. Keep UIDs unique across the archive, part UIDs included. The resource
   and part tables are global (`upvh.py lint` checks it).

## Open

1. The spec manager's UPVH consumer (Engine+0x778 vtable +0x48), and the
   runtime use of record fields 0x0C (bits past 1), 0x0E to 0x12 and 0x2C.
   Decoded since: 0x0C bits 0 and 1 and the hinge pop counts at 0x16/0x18
   (#196, `damage.md`), 0x2A and 0x34 (the shader's panel indices,
   `damage.md`).
2. Light flags (decoded in `lights.md` but b0), attachment kinds (the gauge entry's second u32 is the
   needle sweep: `cockpit.md`, "Gauges"). Steering hinge, role-47 marker and head camera:
   `cockpit.md`.
3. The engine's trigger conditions for the animation kinds and the
   remaining descriptor bytes (see "Panel animations").
