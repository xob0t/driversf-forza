# Removing dependencies on the host vehicle

[Host selection](hosts.md) still determines the starting UPVH hierarchy,
collision shapes and handling base. The converter replaces geometry, adapts
the hierarchy and normally supplies the paint, cockpit and engine recordings.
A port can carry the right mesh and still move the wrong panel or run out of
light entries.

## Current evidence and next checks

The December 2026 baseline (`9e7c2aa0`, before #825) used 98 hosts for
721 ports. All 721 reported Forza sound with those inputs. The bank
structure and fallback path still use vanilla data. The replays below
use that roster. Each experiment has its own build and controls.

* **Moving panels.** [Source animation](forza-animation.md) identifies
  54 cars with in-race clips among 714 readable declarations. Seven
  remain unclassified. Of the 54, 31 have wings, 16 have headlights and
  eight have vents, with one wing/vent overlap. Only 13 of the 31 wing
  cars inherited an animated spoiler and only seven assigned geometry
  to it at LOD 1. Check the source mesh and ancestry before assigning a
  panel. The Rt 12 R has a fixed wing (#825). [DSF playback](panel-playback.md)
  supplies the controller. The four-car trial in PR #837 covers simple
  speed spoilers. Staged wings, vents and pop-up lights remain separate.
* **Hierarchy.** 38 of the 54 inherited no tracks. The highest transform
  index plus one ranged from 14 to 28. Check the 32 transform slots,
  64 panel indices, hinge stack and collision offsets together. See the
  [hierarchy writer](hierarchy.md) and PR #835 for independent panels.
* **Lights.** The [production replay](lights.md#generated-light-entries)
  generated 4,079 entries on 530 cars. Mixed damage parents (187 cars),
  empty plans (three) and the Kenworth (46 groups for 31 IDs) kept donor
  allocation. Cars sharing IDs fell from 79 to 41, unassigned fog groups
  from 59 to 32 and wrong-end assignments from 15 to five. These are
  replay counts. Twelve cars were rebuilt for PR #836.
* **Exhaust and other markers.** PR #834 found unique mounts for 35
  outlets on 18 of 21 ports without donor exhaust markers. Keep marker
  occurrences and paired attachment rows together. See the [marker
  readers](marker-roles.md) for the remaining unknowns under #394.
* **Collision.** DSF [rebuilds the compound root bounds](pdl.md#loaded-roots-confirmed-runtime)
  on load. Four cars confirmed this. The child shapes still come from the donor.
  The 175 FH1 physics meshes need a verified coordinate transform.
  The 546 FM4 archives lack the same file.

For the `9e7c2aa0` baseline, use `cars` in `dngvehicles.json`. Count repeated
non-null IDs in each car's `lights.lamps` and rejected groups in
`lights.unlit`. Join `host` to vanilla UPVH records and check
`damage.sections["1"]` for LOD 1 spoiler assignments.

To replay the new lamp allocation, run
`uv run python tools/re/light_table_spike.py survey <batch>` with the
completed baseline batch and cached sources. Separate instructions cover
the [original animation ZIPs](forza-animation.md#scope-and-reproduction),
[exhaust mounts](exhaust-mounts.md#offline-replay),
[marker occurrences](marker-roles.md) and [collision bounds](pdl.md).

## Repeating the field inventory

Use a small batch that wrote both `batch-report.json` and `dngvehicles.sp`.
A packages-only build lacks the merged archive that `diff` reads.

```powershell
New-Item -ItemType Directory -Force out/hf
uv run python tools/re/host_free.py rules --json out/hf/rules.json
uv run python tools/re/host_free.py diff --build out/batch/b1 --json out/hf/diff.json
uv run python tools/re/host_free.py inventory --rules out/hf/rules.json --diff out/hf/diff.json
```

`diff` matches records by type, role and occurrence, then compares the
corresponding table entries. The vanilla rules below cover 150 vehicles.
The field tables and original light experiment describe the **October 2026
baseline** of 573 ports before #389. Keep those counts tied to that build.

## Rules the vanilla fleet follows (confirmed-static)

`host_free.py rules` over the 150 vanilla UPVHs. These are the rules a
generated hierarchy has to keep, and whether a generator can rely on them.

| Rule | Holds on |
| --- | ---: |
| record 0 is the only root (type 4), subtree = record count | 150 / 150 |
| the root's children are the chassis records (type 5), then one role-38 part holding everything else | 143 / 150 |
| markers, lights and gauges (types 3, 17, 18) are leaves | 148 / 150 (267, 268: a role-0 marker holds the hubs) |
| records with a part UID are exactly types 1, 2, 5; every UID is a full-entry MODL part | 150 / 150 |
| marker, hinge, body, gauge, mirror, light, LOD-link, attachment and wheel indices: 0..n-1, each once, in record order | 150 / 150 each |
| collision offsets fall in record order, the root's model last in the PDL | 150 / 150 |
| PDL model count = records with a collision model | 149 / 150 (273) |
| +0x34 transform slot over part records: 0, 1, 2 ... in record order, some parts without one | 150 / 150 |
| +0x2A panel-data index over part records: from 0 in record order, steps of 0 or 1 | 150 / 150 (strictly +1: 129) |
| +0x0C bit 0, +0x16, +0x18 = `damage._tree_fields` | 10,956 / 10,959 records |
| +0x0C bit 1 = a wheel record below this one (not counting itself) | 10,959 / 10,959 |
| +0x0C bit 4 only on the root | 10,959 / 10,959 |
| +0x0C u32 = full descendant type + hinged-descendant bitmask (`upvh.subtree_masks`) | 10,959 / 10,959 |
| +0x10 bit 0 = type 1 (panel damage enabled; 14 wheels ignored by `00880460`) | 10,945 / 10,959 (3,717 / 3,717 type-1) |
| +0x10 bit 2 = mirror index >= 0 (wing-mirror spring, `00874B00`/`008A3820`) | 10,959 / 10,959 |
| +0x10 bits 22..23 = 0 on disk (overwritten at load time by `0088E401..0088E439`) | 10,959 / 10,959 |
| +0x24, +0x2E optional table indices = -1 | 10,959 / 10,959 |
| +0x2D cargo detach bits 0..1 = 0 (`role == 0x58` in `0089DAA0`, 0 vanilla) | 10,959 / 10,959 |
| +0x36, +0x3C root-hull primitive link = (-1, 0) | 10,942 / 10,959 |
| +0x38 alternate PDL collision offset = -1 | 10,958 / 10,959 (`273` rec 29 = `2960`) |
| a parent lists its light children before all its other children | 2,917 / 2,917 parents |
| gauge children come right after the lights (all under role 185) | 145 / 145 |
| a light's parent is a part record | 2,179 / 2,179 |
| light ids are a permutation of 0..n-1 | 150 / 150 |
| light id = table index | 1 / 150 (ids run backwards within each parent's group) |
| light +0x20, +0x24 = pi, pi; position w 1, direction w 0 | 2,179 / 2,179 |
| light +0x30..0x3F: one value per vehicle (3 values cover 123 entries) | 150 / 150 |
| hinge +0x28..0x2F zero, pivot w 1, axis w 0 | 2,616 / 2,616 |
| hinge (limit, param) = the most common value for its (type, role) | at least 2,565 / 2,616 |
| body 4x4 identity, +0x90 zero | 3,438 / 3,462 |
| wheel quaternion (0, 1, 0, 0) at -x, identity at +x | 594 / 620 (the rest: camber, 0.2 deg) |
| attachments hang on role 85/86 markers; +0x10 is an exterior MODL part | 150 / 150; 864 / 875 |
| stock animation has four keys per descriptor (+0x26 and +0x2E, both u16) | 150 / 150 |
| header +0x30..0x31 zero | 150 / 150 |
| header type 26, +0x1C..0x25 zero, +0x38..0x4F 0xFF | 150 / 150 |
| header +0x34 = 0x0CE8 and +0x54 constant | 148 / 150 (192, 257) |

The record words `upvh.md` lists as undecoded, by how much of them a (type,
role) table would fill (records whose value is the most common one for their
type / for their (type, role), of 10,959):

| Word | By type | By (type, role) | Values |
| --- | ---: | ---: | --- |
| +0x0C bits 2..15 | 9,114 | 10,607 | 0, 4 |
| +0x0E | 9,272 | 10,513 | 0, 1, 0x4000 ... (7) |
| +0x10 | 8,651 | 10,589 | 22 values |
| +0x12 | 8,907 | 10,572 | 15 values |
| +0x2C | 8,705 | 10,184 | 3, 1, 0x403 ... (8) |
| +0x24, +0x2E | 10,959 | 10,959 | -1 |
| +0x28, +0x32, +0x36..0x3C | 10,878 to 10,958 | same | -1 or 0, a few others |
| +0x44, +0x48 | 10,817 | 10,817 | 1, 4 |
| +0x4C | 8,215 | 8,226 | exporter pointers |

So these words were about 96% a function of `(type, role)` in the original
offline survey. **Static RE (`Driver.exe` 1.04, December 2026) has now decoded
100% of them** (`upvh.md`, "Why 3–4% of vanilla records differed from their
`(type, role)` mode"): `+0x0C/+0x0E` is a single 32-bit descendant type +
hinged-descendant bitmask (`10,959/10,959` exact via `upvh.subtree_masks`);
`+0x10/+0x12` is a single 32-bit flags dword where only bits `0`, `1`, `2`
(`mirror >= 0`, `10,959/10,959`), and `(bits 16..21 != 0)` (hinge axis) are
read from disk (bits 22..23 are overwritten at load time; bits 3..15 and
25..31 are unread; bit 24 is read only by dead uncalled `0088CE30`); `+0x2C`
is unread and `+0x2D` is cargo-only (`role 0x58`); `+0x24/+0x2E` are optional
table indices (`-1` everywhere); `+0x32` is `vmask`; `+0x36/+0x3C` is the
root-hull primitive link; `+0x38` is the alternate/damaged PDL offset
(`sid=273 rec=29 = 2960`); and `+0x44..+0x4F` is load-overwritten on wheels
(`+0x44`) / unread (`+0x48..+0x4F`). No blind record template words remain.

Where lights hang (parent role, 2,179 lights): rear lamps under the chassis
part 38 (802), the rear bumper 36 (131), the boot 5 (115), misc 0 (61), the
hatch 124 (11). Front lamps under the head lamp parts 50 and 51 (298 each),
the front bumper 35 (130), the front structure 37 (101), misc 0 (68), the
bonnet 4 (42), the wings 33/34 (33 each), the mirrors 40/41 (20 each, side
repeaters).

Marker parents (most common): 47 steering, 10/11 seats, 71/72, 76, 92 and the
85/86 attachment markers under the chassis part 38; 77 exhaust under the exhaust
parts 15/136 (237) or 38 (43); 69/70 under the head lamp parts; 65/67 under the
front doors; 73/74 under the mirrors; 63 under glass; 64 under glass or the boot;
46 under the front bumper; 75/81 under the front structure.

Engine limits that bound a generated hierarchy: 32 lamp objects per car and 32
`g_v4LightColours` (entry 0 = no lamp), so at most 31 lamps
(`lights-re.md`); 32 panel transforms (`g_PanelTransforms[96]`, slot at most 31)
and 64 panel-data entries (`g_v4PerPanelData[64]`) (`damage.md`); 4 exhaust
slots with no bounds check (`upvh.md`). The vanilla maxima are 27 lights, 32
markers, 25 hinges, 31 bodies, 91 records, slot 26, panel-data index 31,
10 to 32 collision models with 1 to 10 primitives each.

## Field inventory

`host_free.py inventory` (the table is the tool's `FIELDS`, with the rule and
diff counts filled in). Classes: **generated** (we write it from Forza),
**adjusted** (the host's value moved or scaled), **copied** (the host's value as
is, understood), **copied blind** (the host's value, not understood). "Ports
changed" counts table entries or records over all 573 ports where the port's
value differs from its host's.

| Chunk | Field | Class | Written by | Meaning, evidence | Vanilla rule holds | Ports changed |
| --- | --- | --- | --- | --- | --- | --- |
| header | magic AWHF | copied | | format magic | | |
| header | +0x04 model UID | generated | `clone_vehicle.renew_uids` | MODL part 0's UID | 150/150 | 573/573 |
| header | +0x0C type 26 | copied blind | | | 150/150 | 0/573 |
| header | +0x10 record count | adjusted | exhaust, `add_gauge_records` | | | 209/573 |
| header | +0x14 hierarchy id | generated | `clone_vehicle.patch_ids` | spool id; the VO3D is found by it | 150/150 | 573/573 |
| header | +0x18 PDL size | copied | | PDL edited in place | 150/150 | 0/573 |
| header | +0x1C..0x25 zero | copied blind | | | 150/150 | |
| header | +0x26 key count, +0x2E descriptor count, animation tables | copied blind | | 13 vehicles with tracks, since decoded in [Panel playback](panel-playback.md) | 150/150 | 0/573 |
| header | marker, gauge counts | adjusted | exhaust, `add_gauge_records` | | | 209/1146 |
| header | light count | copied | | the host's entries, whatever the Forza lamps | | 0/573 |
| header | hinge, body, mirror, LOD-link, attachment, wheel counts | copied | | | | 0/3438 |
| header | +0x34 0x0CE8, +0x54 constant | copied blind | | | 148/150 | 0/1146 |
| header | +0x38..0x4F 0xFF | copied blind | | | 150/150 | |
| records | the record set: which parts, markers, lights, gauges, in what order | copied | | the host's tree; record order fixes every index below | see rules | |
| records | +0x00 part UID | generated | `renew_uids`, `remap_upvh_parts`, `split_rear_wheel` | MODL part, halves swapped | 150/150 | |
| records | +0x08 type | copied | | | | |
| records | +0x0A role (parts) | copied | | panel kind (`damage.md` roles) | | |
| records | +0x0A role (markers) | copied blind | | 47, 10, 11, 77 decoded at the time. See the later [marker audit](marker-roles.md). | | |
| records | +0x0C bits 0, 1 | adjusted | `move_subtree`, `add_gauge_records` | a part child; a wheel below | 10956/10959; 10959/10959 | 490/42189 |
| records | +0x0C bit 2 | copied blind | | on most part records with a body | | 0/42189 |
| records | +0x0E, +0x10, +0x12 | copied blind | | (type, role) fixes 96-97% | | 0/126567 |
| records | +0x14 subtree size | adjusted | exhaust, damage remounts, gauges | | | 1218/42189 |
| records | +0x16, +0x18 hinge pops | adjusted | `_tree_fields` | | 10956/10959 | 867/42189 |
| records | +0x1A marker index | adjusted | exhaust insert/remove | | 150/150 | 2970/42189 |
| records | hinge, body, mirror, LOD-link, attachment, wheel indices | copied | | | 150/150 each | 0/253134 |
| records | +0x26 gauge index | adjusted | `add_gauge_records` | | 150/150 | (added records) |
| records | +0x30 light index | copied | | | 150/150 | 0/42189 |
| records | +0x20 collision offset | copied | | | 150/150; 149/150 | 0/42189 |
| records | +0x2A panel-data index | copied | | s9 byte 1 of every vertex | 150/150 | 0/42189 |
| records | +0x34 transform slot | copied | | s9 byte 0 of every vertex | 150/150 | 0/42189 |
| records | +0x2C | copied blind | | 1 or 3; 0 or 4 | | 0/42189 |
| records | +0x24, +0x28, +0x2E, +0x32..0x3D | copied blind | | -1 / 0 fill | | 0/42189 |
| records | +0x44..0x4F | copied blind | | exporter leftovers | | 0/42189 |
| hinges | pivot: wheels, hub knuckles 155/156 | adjusted | `patch_hubs`, `settle_wheels` | moved with the hub | | 3420/4550 |
| hinges | pivot: struts 188/190 | copied | | not moved | | |
| hinges | pivot: steering column | generated | `cockpit.patch_hierarchy` | Forza hub | | 570/573 |
| hinges | pivot: gauge cluster 185 | adjusted | `cockpit.patch_hierarchy` | mean of the gauges | | 442/525 |
| hinges | pivot: panels | adjusted | `DamagePlan.patch_upvh` | host panel box to Forza panel box | | 3588/4523 |
| hinges | axis: steering column | generated | `cockpit.patch_hierarchy` | | | 570/573 |
| hinges | axis: the rest | copied | | door verticals, bonnet x ... | 2616/2616 | 0/9598 |
| hinges | limit, param | copied blind | | per role; doors with limit 0 still swing | 98% by role | 0/9046 |
| bodies | rotation | copied | | panel frame | | 0/12885 |
| bodies | position: panels | adjusted | `DamagePlan.patch_upvh` | panel centre, box-mapped | | 8853/10593 |
| bodies | position: wheels | adjusted | `patch_hubs` | negated hub | | 2292/2292 |
| bodies | inertia: panels | adjusted | `DamagePlan.patch_upvh` | scaled by the box ratio | | 8853/10593 |
| bodies | inertia: wheels; mass | copied | | kg | | 0/15177 |
| bodies | +0x50 4x4, +0x90 zeros | copied blind | | identity | 3438/3462 | 0/10593 |
| markers | steering 47 | generated | `cockpit.patch_hierarchy` | wheel, hands, chase driver, head camera x | | 1152/1158 |
| markers | seats 10/11 position | generated | `cockpit.patch_seats` | driver model | | 1140/1153 |
| markers | seats 10/11 quaternion | copied | | seat tilt | | 0/1153 |
| markers | exhaust 77 | generated | `exhaust.patch_upvh` | smoke, backfire, sound | | 1773/2326 |
| markers | attachment markers 85/86 | copied blind | | | 150/150; 875/875 | 0/6760 |
| markers | other markers (92, 63/64, 65/67, 69/70, 71..76, 81, 46, 0 ...) | copied blind | | at the host's positions | | 0/16908 |
| gauges | needle pivot, dial quaternion, sweep | generated | `cockpit.patch_hierarchy` | `cockpit.md` Gauges | | 2659/3378 |
| gauges | gauge id, hide flag | copied | `add_gauge_records` adds missing ids | | 270/270 | 0/2252 |
| mirrors | position | generated | `cockpit.patch_hierarchy` | Forza mirror | | 1004/1092 |
| lights | position, direction, flags | generated | `LampPlan.patch_upvh` | `lights.md` | | 35717/43810 |
| lights | entry count, ids, type-17 records and parents | copied | | a lamp breaks with its record's parent | 150/150; 2179/2179 | 0/8762 |
| lights | +0x20 pi, pi | copied | | cone angles? | 2179/2179 | 0/8762 |
| lights | +0x30 tail | copied blind | | exporter leftover | 2179/2179 | 0/8762 |
| LOD links | interior, exterior part UIDs | generated | `renew_uids`, `split_rear_wheel` | | 1237/1237; 150/150 | |
| attachments | position, +0x18 | copied blind | | never moved | | 0/6760 |
| attachments | +0x10 exterior part UID | generated | `renew_uids` | | 864/875 | 3351/3380 |
| wheels | hub position | generated | `patch_hubs`, `settle_wheels` | Forza wheelbase, track, ride height | | 2292/2292 |
| wheels | quaternion | copied | | side, camber | 594/620 | 0/2292 |
| PDL | header | copied | | | 150/150 | |
| PDL | root hull | adjusted | `DamagePlan.patch_upvh` (hull) | host body box to Forza body box | | 573/573 |
| PDL | panel boxes | adjusted | `DamagePlan.patch_upvh` | scaled 0.67-1.5x | | 8853/10593 |
| PDL | wheel cylinders | adjusted | `fit_wheel_collision` | radius, width from the tyres | | 2292/2292 |
| PDL | primitive flags (0x900/0x901) and other words | copied blind | | | | |
| VO3D | +0 spool id | generated | `clone_vehicle.patch_ids` | | 150/150 | |
| VSRT | engine sound | generated | `engine_sound` | host's on failure | | |
| SPSR | paint sets | generated | `paint.install` | | | |
| MODL | LOD tables, submodels | generated | `rebuild_modl` | | | |
| MODL | part records: which parts, their boxes | copied | | the host's oriented boxes; runtime use untraced | | |
| DRSP | materials (MACO) | adjusted | `dsf_materials` | host materials, Forza atlas | | |
| SSIC | VSCT category byte | copied | | vehicle class | | |
| SSIC | VSCT other bytes | copied blind | | | | |
| Lua | vehicleStats | adjusted | `register.lua`, `stat_bars` | bars generated, the rest the host's | | |

VO3D, all 181 parameters any port or host sets, classed from the diff: a
parameter some port changes is generated when `handling_dsf` writes it from the
Forza car (rules Z, A, TP, CY, CZ) or the cockpit, camera and gauge code writes
it, else adjusted (rules M, F, W, G, the feel and drivetrain groups taken from a
donor vanilla car, the settle). A parameter no port changes is copied if
`handling.PARAMS` or a research note gives its meaning, else copied blind.

| Class | VO3D parameters |
| --- | --- |
| generated (27) | p0 p15 p16 p17 p18 p30 p32 p42 p87 p95 p160 p298 p360 p366 p367 p392 p430 p431 p432 p516 p535 p536 p537 p538 p559 p605 p606 |
| adjusted (68) | p1 p2 p3 p4 p13 p25 p166 p188 p276..p281 p292 p301 p304 p344 p345 p352..p358 p361 p362 p364 p365 p368 p369 p371 p373 p374 p376 p379..p382 p385..p391 p393 p411 p470 p496 p497 p505..p511 p517 p519..p521 p526 p529 p530 p569 p599 |
| copied (19) | p24 p40 p183..p187 p239 p275 p282 p302 p305 p469 p522 p523 p524 p525 p596 p597 |
| copied blind (67) | p14 p38 p39 p138 p310 p313 p349..p351 p375 p410 p433..p435 p438 p443 p451..p456 p458 p492 p493 p502..p504 p512 p513 p527 p528 p532 p540 p542 p546 p547 p561 p571..p595 p598 p600 p601 p604 |

Of the 67 blind ones, 12 have one value wherever a vanilla car sets them (p310,
p349..p351, p435, p438, p443, p540, p594, p595, p600, p604), and 21 are set on
140 or more of the 150 cars (p38, p375, p434, p452, p453, p455, p492, p502..p504,
p527, p528, p532, p561, p583..p585, p589, p592). The rest vary from car
to car with no meaning attached. p571..p593 are read by `FUN_00874B00` and
`FUN_0088F630` (`handling.md` appendix) and nobody has traced them.

### Counts per class

| | generated | adjusted | copied | copied blind |
| --- | ---: | ---: | ---: | ---: |
| UPVH fields (table rows) | 14 | 16 | 22 | 18 |
| VO3D parameters | 27 | 68 | 19 | 67 |
| other per-vehicle chunks | 4 | 2 | 2 | 1 |

### What the counts mean

On the October build, 8,454 marker entries and 3,380 attachment
entries retained donor positions across 573 cars. Record flags also
stayed unchanged. A (type, role) lookup predicted 96% of them. The
exceptions matter because a zero flags word can hide a whole subtree.
The tree writer can recompute indices and sizes from record order.
Choosing which parts to generate and where to attach them still
requires source geometry and evidence from DSF's readers.

VO3D is the bigger unknown: 67 parameters copied blind, 68 adjusted from the host
or a donor. Handling has no crash risk (VO3D is a sparse override list, and
missing entries fall back to the engine's defaults), but it decides how the car
drives, and `handling_dsf` was tuned against host values.

## Historical failures by dependency

The October survey tied missing lamp entries to the copied light table
(#146, #261), mirror placement to record order (#193, #269), and steering
and exhaust failures to marker records and stale tree fields (#318, #334,
#273). Collision shapes (#210, #317), decal UVs (#306) and door counts
(#239, #243) also depended on the donor. See [current evidence and next
checks](#current-evidence-and-next-checks) for remaining dependencies.

## Proposed hierarchy generator

The design below records hypotheses from the original inventory. A common
value in the vanilla fleet is a check. Decode the fields and their consumers
before introducing a conversion rule.

The aim is a hierarchy written from the Forza car's sections against one fixed,
well-understood template car, rather than a host chosen per car and patched.
The template supplies only what we can't derive: the blind words, the PDL
primitive kinds, a crush field and a decal layout. Everything below is written
in one pass, in record order, before any geometry is written, because vertices
carry the transform slot, panel-data index and light id (s9 bytes 0, 1, 2).

### Record order and indices

Build the tree with `upvh_writer.Node`, then flatten depth-first. All
indices follow from the flattened order, so nothing renumbers after a later
edit:

- root (type 4), then the chassis record(s) (type 5, leaves), then one part with
  role 38 holding everything else (143 of 150);
- under each parent: its lights first, then gauges (only under 185), then parts
  and markers;
- marker, hinge, body, gauge, mirror, light, LOD-link, attachment and wheel
  indices: 0..n-1 in record order (150 of 150 each);
- transform slots +0x34 and panel-data indices +0x2A over part records in
  record order, slot only on parts that move on their own, panel-data indices
  shared only where vanilla shares them; slot at most 31, index at most 63;
- collision models written in reverse record order with the root's last, the
  offsets taken from the written PDL;
- subtree sizes from the tree, then `_tree_fields` for +0x0C bit 0, +0x16 and
  +0x18, and bit 1 from the wheels below. Writing these from the final tree
  rather than patching them after each edit removes the class of crash behind
  #187/#193 (stale pops) and #273.

### Roles, flags and the blind words

Roles come from the Forza section that makes each part (the mapping
`damage.section_rule` uses today, in reverse). The flags (+0x0C bit 2, +0x0E,
+0x10, +0x12, +0x2C) and fill words come from a (type, role) table built from
the template, or from the fleet's most common value for that pair (96-97% of
vanilla records match it). The 3-4% that don't are the risk. Before trusting the
table, check which of those words `FUN_0088E310` (the UPVH parser) and the
damage code read.

### Hinges and bodies

Hinge pivot and axis come from the Forza panel. Doors and wings get a vertical
axis on the front shut line, the bonnet the x axis at its rear edge, the boot at
its front edge, bumpers the z axis through their centre, the steering column
from the cockpit, wheels and knuckles from the hubs. Limit and param come from
the role's vanilla mode (98% of hinges). Bodies get the panel's centre of mass,
an inertia from its box, and the role's vanilla mass (bumpers 12-20 kg, doors
8-9 kg). The rotation stays identity, except for tilted panels (bonnet and boot)
where vanilla tilts it.

### Light entries

Use the [production planner](lights.md#generated-light-entries) from
PR #836. Assign one ID per drawn group only when every group has a
unique parent and the complete set fits. Bind panels before assigning
IDs. Resolve parents again after gauge, mirror and exhaust edits, then
write type-17 leaves and refresh ancestor flags. Donor plans locate
rows by current ID because inserting animation keys moves the table.

### Markers

The steering marker (47) and seats (10/11) follow the cockpit. The
head camera uses the eye relative to the steering marker. Exhaust
markers (77) follow the tailpipes, with four runtime slots. An inserted
leaf must be reachable through every ancestor (PR #834).

PR #838 identifies glass effects on 63–68, coupling on 45/46 and engine
sound on 81. All 875 stock attachment rows repeat the xyz of markers
85/86. The attachment reader uses that second copy. Preserve both.
No dedicated position reader has been established for 69–76 or 92.

### Collision (PDL)

Wheel cylinders follow the tyres. The root hull and panel boxes still
use mapped donor geometry. On type 26, DSF recomputes the compound
bounds from the oriented children at `00BD5200`. The four loaded roots
in PR #839 matched the predicted union within 0.1 µm. Rewriting the
stored aggregate would leave the contact shapes unchanged. Before
replacing children, verify source coordinates and test detached panels.
No exact rule for the stock panel boxes emerged from comparing the
intact mesh bounds of 2,751 panels.

### Damage panels

Panel records come from Forza's parts: the shut-line components `damage.md`
("Doors and wings as Forza parts") already finds, `bumperF/R`, `hood`, `trunk`,
`headlight*`, `mirror*`, `exhaust*`, glass. The number of doors comes from the
car (2 or 4, side doors 52/53 for vans), not from the host. Mirrors go under
their mount from the start, so `_remount_mirrors` and its blockers are no
longer needed. Each panel gets its MODL part (full entry) and, where vanilla has
one, an exterior part and LOD link. Crush targets (s12) and decal UV1 still need a
source field. Map the template's field per role through the normalised panel
box, as today's host field does, but always from the same well-understood car.

### What stays from the template, and why

*Updated 2026-12-25 after #903 Item 5 static RE (`upvh.md`, `vehicle-model.md`):*

- **No longer needed from a template (confirmed-static decoded / unread):**
  - Every UPVH header constant (`+0x1C/+0x24/+0x29/+0x30` optional counts = 0;
    `+0x34`, `+0x38..+0x4F`, `+0x54..+0x5F` unread) and every UPVH record word
    (`+0x0C..+0x0F` derived 10,959/10,959 by `upvh.subtree_masks`; `+0x10..+0x13`
    derived by `upvh.record_flags`; `+0x24/+0x2E = -1`; `+0x2C/+0x2D/+0x44..+0x4F`
    unread or load-overwritten). `upvh_writer.make_header`, `make_record`, and
    `Tree.encode(derive_flags=True)` build UPVHs with zero template bytes.
  - Unreferenced `kind=0` MODL parts (the 620 chassis shadow duplicates across
    150 vanilla cars, e.g. Desanne parts 7, 8, 23, 25): 100% unreachable at
    runtime (zero UID references outside their own MODL header; `006A5A70`
    registers by UID only).
  - MODL part oriented boxes (`+0x00..+0x3F`): unread at runtime on vehicles
    (`006C0690`/`006C0DE0` read only `+0x48`/`+0x4C`; `008C7430` uses vehicle
    bounds; `006A52B0` only checks finite/non-degenerate axes at load).
- **Still remaining before a single-template UPVH generator can replace host selection:**
  - **6-wheel vehicles (`dims.middle_axle`):** FH4 6x6 trucks are not yet
    supported by `hierarchy_gen.py` (guarded with a clear `ValueError`; 0 of
    721 FH1/FM4 cars are 6-wheelers).
  - **Base materials (`MACO`) & chassis texture slot, plus fallback-only
    `VSRT`/interior:** detailed in [Single-template `--host-free`
    mode](#single-template---host-free-mode) below.
  - Start with no inherited animation; add tracks only for verified moving parts.

### Single-template `--host-free` mode

Opt-in `--host-free` (`port_car.py` and `port_batch.py`, default `False`,
isolated in `builder_version.car_key` / `carstore`) combines all five
host-free pillars against fixed template **`266` ASYM Desanne**
(`HOST_FREE_TEMPLATE_ID = 266`, unless an explicit `--host` overrides it),
skipping per-car `host_select` for vehicle cloning:

- **Decoupled from host `266`:**
  - **UPVH + MODL skeleton (`#1117`):** generated from Forza geometry + the `266`
    structural schema (`hierarchy_gen.py`), with zero blind header/record bytes,
    zero dead `kind=0` MODL shadow parts, clean empty `full`/`exterior` MODL
    skeletons (zero donor LOD geometry copied), PR #1110 panel
    OBBs/masses/inertias/hinges, direct mirror mounting, generated lights
    (`generated_lights`), active markers only, and FH4 directional wheel spinner
    splitting (`entry.split_wheel_hubs` with `allow_empty=True` on generated
    skeletons).
  - **Root collision hull PDL (`#1137`):** derived directly from the Forza
    body's silhouette and wheel arches (`hull.derive_root_hull`: 2-box sedan/coupe
    or 3-box pickup/open-bed compound OBB hull + `DamagePlan._patch_root_hull`),
    zero root hull boxes copied from `266`.
  - **Crush displacement (`s12`) & planar decal (`UV1`) fields (`#1138`):**
    synthesized directly from Forza panel geometry via `mesh_fields.py`
    (`synthesize_crush` and `synthesize_decal_uv1`) inside `DamagePlan`
    (`host_free_layout` path, skipping `host_setup` completely). Zero donor
    `s12`/`UV1` bytes are copied from template `266`'s mesh; lit-lamp shatter
    tiles and glass crack/shatter tiles are assigned directly with zero
    non-lit body leakage into the lamp shatter tile.
  - **Licence plates (`#1130`):** planned with `plates.plan(..., host=None)`
    using `plates.standard_plates()` (canonical `0.2598 × 0.1230 m` front /
    `0.2603 × 0.1221 m` rear standard plates) and synthesized directly via
    `plates.synthesize_plate_mesh()`
    (stride-32 VDCL, `PLATE_MATERIAL_FULL`/`PLATE_MATERIAL_EXTERIOR`, panel-bound
    `s9`, synthesized `s12`, and `PLATE_CLEAN_UV1`), with zero reads of `266`'s
    plate submodels.
  - **SSIC `VSCT` metadata & occupant rig (`#1136`):** derived from Forza data
    via `clone_vehicle.derive_vsct_spec` (`port_car.derive_host_free_vsct`,
    including `sport_roof_clearance` for `DriverSport` -> `DriverSport_t`
    promotion and `List_UpgradeDrivetrainTransmission` CVT / single-gear EV
    `is_automatic` detection). Written into `dngvehicles.sp` (single-car and
    bulk batch merge), `.dsfcar` packages (`car_package.make_bytes(...,
    vsct_override=...)`), and passed to `cockpit.vsct_rig(..., rig=...)` so
    `patch_seats` aligns the driver to the derived rig.
  - **`vehicleStats` metadata (`#1131`):** derived from Forza `gamedb.slt` via
    `vehiclestats_meta.derive` (`year`, `cylinders`, `drivetrain`,
    `powerImperial`/`powerMetric`, `torqueImperial`/`torqueMetric`,
    `weightImperial`/`weightMetric`, `onlineGroup`, `tier`, `price`) alongside
    `handling_dsf.stat_bars` (`speed`/`strength`/`drift`), emitted into
    `dngvehicles.lua`, `.dsfcar` `car.json`, and `packages.lua` for
    `register.lua`.
  - **VO3D handling, cameras, mirrors, visual wheel kinematics, and damage
    parameters (`#1116`):** synthesized from `FUN_0088AC20` defaults via
    `handling_dsf.synthesize_vo3d` using the car's own wheel hubs (`hub_y`,
    `axle_mid`), Forza physics, pre-handling Forza overlays (`p430..p435`
    cockpit eye, `p87`/`p95` rim grip, `p538`/`p559` hands, `p605`/`p606`
    speedometer dial, `p535..p537` windscreen bonnet camera), and offline
    5-neighbor catalog medoids. `settle_wheels` and `fit_forza_sound`
    (`p596 = 0`) run afterward on the synthesized VO3D.
  - **Engine sound (`VSRT`) primary path:** `forza_sound_plan` selects the
    car's Wwise template bank independently by Forza engine match (`721/721`
    cars).
  - **Paint (`SPSR`), cockpit (`N+1000`), and HUD stat bars:** built from Forza
    (`paint.install`, `cockpit.convert_interior`, `handling_dsf.stat_bars`).
- **Exact remaining items still using template `266` Desanne on `--host-free`:**
  1. **Base materials (`MACO`) & chassis texture slot (`dsf_materials`):**
     template `266`'s material definitions (paint/chrome/glass/trim/wheel slots
     and interior material lighting) plus shared SSIC `GPCH` shaders.
  2. **Fallback-only paths:** `VSRT` engine sound fallback uses
     `HOST_FREE_SOUND_FALLBACK_ID = 236` (`Pontiac Trans Am 1980`, `284,384` B =
     `0x456E0`, `VSVH+SBAK` only) instead of template `266`'s `408,592` B
     (`0x63C10`, `VSVH+SBAK+GRBK`, 2nd largest in vanilla), freeing `124,208` B
     of `NONR` headroom so full factory paint palettes and active-spoiler `UPVH`s
     fit under the `0x6D000` SSLP buffer even without Forza engine audio (unless
     `--sound-host` overrides it). Interior `N+1000` fallback (only if
     `--no-cockpit` or cockpit conversion fails) keeps template `266`'s interior
     MODL LODs for `host_interior` material layout discovery and that fallback.
  3. **6-wheel vehicles (`dims.middle_axle`):** not yet supported by
     `hierarchy_gen.py` (`0/721` FH1/FM4 cars); `port_car` automatically detects
     `dims.middle_axle is not None` and falls back to legacy `host_select` with
     `host_free=False` / `host_free_hierarchy=False`.

**Production default switchover & 721-car roster sweep (2026-12-26):**
- Host-free mode is now the production default for `port_car` and `port_batch`
  (`build` and `plan`; `--host-free` kept for compatibility; `--legacy-host`
  opts out to per-car `host_select`; an explicit `--host <id>` without
  `--host-free` honors legacy donor `<id>`, while `--host <id> --host-free`
  runs host-free against template `<id>`). `forza2dsf.ConvertOptions.host_free_hierarchy`
  remains `False` as the low-level default.
- **Template `266` `VSRT` `NONR` starvation fix (`HOST_FREE_SOUND_FALLBACK_ID = 236`):**
  An earlier 721-car `--host-free --cache-only --packages` sweep on `ocean`
  (`a9a3223e`) exposed two bugs from template `266`'s `408,592`-byte (`0x63C10`,
  `VSVH+SBAK+GRBK`) `VSRT` — the 2nd largest `VSRT` in all 150 vanilla vehicles,
  leaving only `37,872` B (`36,848` B before `paint.install`'s `0x400` margin)
  under the `0x6D000` (`446,464` B) SSLP `NONR` buffer: `13/721` active-spoiler
  cars overflowed `0x6D000` (`0x70xxx..0x71xxx`) without Forza audio, and
  `206/708` cars hit `NONR >= 440,000` inside `paint.install` (truncating
  factory paint palettes before `fit_forza_sound` ran, e.g. `LAM_LP7004_12`
  crushed to 1 colour). Swapping the fallback `VSRT` before `forza2dsf.convert`
  to `236` (`Pontiac Trans Am 1980`, `284,384` B = `0x456E0`, `VSVH+SBAK` only,
  `124,208` B smaller than `266`, unless `--sound-host` overrides it) fixes both
  issues while keeping Forza engine sound primary when discs are present.
- **6-wheeler guard (`dims.middle_axle`):** `port_car` detects
  `dims.middle_axle is not None` (FH4 6x6 trucks; `0/721` FH1/FM4 cars) and
  automatically falls back to legacy `host_select` with `host_free=False` /
  `host_free_hierarchy=False`.
- **Full 721-car `ocean` sweep (`--roster --cache-only --packages --no-archive`,
  default host-free, commit `74c7c004`):** **`721/721` built, `0` failed**,
  `721/721` `upvh lint ok`, `721/721` `fallback=None`, `721/721` derived `VSCT`
  and `vehicleStats`, `721/721` `host_free_mesh=True`, `721/721` `dsfcar.validate`
  with `0` problems, `0/721` cars with `NONR >= 440,000` (max `NONR = 362,464` B
  = `0x587E0` on `AUD_TT_07`, `+84,000` B headroom under `0x6D000`), and
  `0/721` paint truncations (`LAM_LP7004_12` keeps all 11/11 factory colours,
  `LAM_DiabloSV_97` 10/10, `MAZ_RX7_97` 5/5, all 13 active-spoiler cars pass
  with `+84,000..+113,952` B headroom). Local ISO + `--no-forza-sound` checks on
  `BUG_VeyronSS_11` (`NONR 0x5F290` with Forza sound / `0x52D10` without) and
  `LAM_LP7004_12` (`0x56E00` / `0x50CB0`, 11/11 colours in both modes) confirmed
  full palette preservation alongside Forza engine audio.

**FH4 host-free pipeline migration & 759-car sweep (2026-12-26):**
- `dsff fh4` (`build`, `fleet`, `stock`, including manual `--tyre` builds) now
  defaults 4-wheel FH4 cars to host-free mode pinned to `HOST_FREE_TEMPLATE_ID = 266`
  (`--legacy-host` opts out to per-car `host_select`; `--host-free` is kept for
  compatibility; explicit `--host <id>` without `--host-free` uses donor `<id>`,
  while `--host <id> --host-free` runs host-free against template `<id>`).
  Existing `specifications.json` manifests without `host_free` deserialize as
  `host_free=False` for backward compatibility, and 6-wheel FH4 vehicles
  (`len(spindles) == 6`: `MER_G63AMG6x6_14`, `HEN_Velociraptor6x6_18`) always
  keep legacy 6-wheel donor selection (`152`, `host_free=False`).
- Full 5-pillar wiring in `build/fh4.py`: passes FH4 `ForzaInfo` (using
  `Data_Car_Buckets` via `host_select.FH4_CAR_BUCKETS`, since FH4 repurposed
  `Data_Car.FamilyBodyID` into Horizon divisions with 418 cars set to `1 = None`)
  into `port_car.build_car` so `derive_host_free_vsct` receives the car's real
  body class, year, and `List_UpgradeDrivetrainTransmission` CVT/EV flag; passes
  derived `VSCT` into both `clone_vehicle.register_clones` and
  `car_package.make_bytes`; wires `vehiclestats_meta` (using
  `FH4_BUCKET_TO_FAMILY`, `26/28 = 92.9%` on vanilla pairs in FH4 vs `4/28 = 14.3%`
  raw) into both `dngvehicles.lua` and `.dsfcar` `manifest["garage"]`; verifies
  `handling_dsf.synthesize_vo3d(..., fh4=True)` (`source="dsf-synth"`) and
  `plates.plan(..., host=None)` alongside FH4 `Plate` locators (`#1135`).
- **Full 759-car offline DB/metadata sweep (`fh4_gamedb.slt` + all 759 player
  archives):** `759/759` passed with `0` errors across `_host()` (`757` default
  `(266, True)`, `2` 6-wheelers `(152, False)` vs `96` legacy donors),
  `host_select.forza_info`, `_transmission_info` (`6` CVT/single-gear EVs),
  `derive_vsct_spec`, `vehiclestats_meta.derive`, and
  `handling_dsf.synthesize_vo3d(..., fh4=True)` (`1` car with `TopSpeed-mph = 0`,
  `LAM_Bellissima_17`, handled via `host_speed_limit=True`).
- **Paired 6-car fleet verification & confirmed-runtime VM probe (`vm2-20261226-094513`):**
  Built paired `--legacy-host` vs default host-free across 5 diverse 4-wheel
  archetypes (`POR_911GT3RS_16` `240->266`, `JAG_IPACE_18` EV `250->266`,
  `FOR_RangerRaptor_19` RHD pickup `203->266`, `MAZ_MX5_16` open-top roadster
  `126->266`, `LR_Defender_97` `239->266`) plus 6-wheel control
  `MER_G63AMG6x6_14` (`152->152`, byte-identical `car.sp` and exact `0.0` pixel
  diff). All `12/12` pass `upvh lint` (`0` problems) and `dsfcar.validate` (`0`
  errors); all `5/5` host-free cars confirm `handling.source="dsf-synth"`,
  `damage.host_free_mesh=True`, exact derived `VSCT` bytes in `car.sp`, derived
  `vehicleStats` in `dngvehicles.lua` and `manifest["garage"]`, FH4 rear
  `forza-locator` + standard host-free plates, and `NONR` `0x51070..0x5C2E0`
  (`+77..+122 KiB` headroom under `0x6D000`). Headless VM probe
  `vm2-20261226-094513` (`-Vm -Asi out\asi\dsfcars.asi -ProbeIds '1,2,3,4,5'
  -ShotSeconds 3 -WaitSeconds 480 -DriveSeconds 4 -Damage -DamagePanels -Views
  'left,front,nose+lit'`) passed `5/5` with `stage=finished crashed=False`: clean
  `vehicleStats` registration, spool/spawn, driving (top `69.5 mph`),
  `fullVisualDamage`/`forceOpenPanels`/`removeAllPanels`, lit lamps, rear/front
  plates, and LHD/RHD cockpit/driver rig.

**Confirmed-runtime validation (2026-12-26, full 5-pillar `--host-free`):**
7 diverse archetypes built paired (`default` per-car hosts `227/147/211/252/248/250/135`
vs `--host-free` single-template `266` Desanne with `--packages --gui`):
`NIS_370Z_10` (coupe, `rig=0` `DriverSport`), `BMW_M5_12` (sedan, `rig=1`
`DriverSaloon`), `LAM_DiabloSV_97` (low supercar, `rig=4` `DriverSport_t` via
roof-clearance promotion), `FOR_F350SuperDuty_08` (heavy pickup, 4-primitive
3-box hull, `LARGE`, 16-char sanitized VSCT name, `cat=0x0b`), `MER_300SLR_55`
(open-top classic roadster, `rig=0`, `cat=0x16`), `NIS_Leaf_11` (EV, `Electric`,
`is_automatic=1`), and `FER_512TR_91` (mid-engine pop-up headlamps, `rig=0`).
All `7/7` pass `upvh lint` (`0` problems), `7/7` `dsfcar.validate` (`0`
problems), `7/7` `host_free_mesh=True` with `0` non-lit body shatter-tile
leaks, `7/7` standard synthesized front/rear plates (`spec="standard"`), exact
derived `VSCT` bytes in both `dngvehicles.sp` and `.dsfcar`, and full derived
`vehicleStats` fields in `dngvehicles.lua` and `car.json` (with `0` extra fields
in `default` builds). Paired `ocean` in-game probes (`-Packages -Damage
-DamagePanels -DamageSide -Views 'left,front,nose+lit' -DriveSeconds 4`, runs
`ocean-20261226-053952-r0`/`053952`, `ocean-20261226-060258`/`060237-r0`,
`ocean-20261226-060237`/`060315`) passed `7/7` with `0` crashes: exact `0.0 mm`
`DriverEye` X/Y parity on `NIS_370Z_10`, `LAM_DiabloSV_97`, and `FER_512TR_91`,
matching `DriverSport_t` head clearance under the Diablo roof, synthesized
front/rear plates moving cleanly with detached bumpers, clean synthesized `s12`
crush and `UV1` scratches/scuffs, and raised lit pop-up headlamps on
`FER_512TR_91`.

**Earlier confirmed-runtime validation (2026-12-26, UPVH + VO3D):** 6 diverse archetypes built
paired (`default` per-car hosts `227/147/248/135/274/225` vs `--host-free`
single-template `266` Desanne): `NIS_370Z_10` (2-door RWD coupe, same-model),
`BMW_M5_12` (4-door RWD sedan), `MER_300SLR_55` (open-top classic roadster),
`FER_512TR_91` (mid-engine pop-up supercar), `VW_GolfR_10` (AWD hatchback,
`p371 = 0.3`), and `MCL_MP412C_11` (active-aero supercar, same-model with
`38.7 cm` `hub_y` delta from `266`). All `6/6` pass `upvh lint` (`0` problems),
`6/6` generated lights, `6/6` Forza engine sound; `render_compare diff`
(`out/rc/host-free`) confirms `0` visual regressions (differences are the
expected model-space `(hub_y, axle_mid)` origin shift to `266` plus `266`'s
plate dimensions). Paired headless VM probe (`-Damage -DamagePanels
-DamageSide -Views 'Bonnet,nose+lit' -DriveSeconds 4`, runs
`vm1-20261226-000013` default vs `vm1-20261226-000534` `--host-free`) passed
`6/6` with `0` crashes: matching launch curves (`NIS_370Z_10` `63.9` vs `64.1`
mph, `BMW_M5_12` `75.3` vs `75.2` mph to `0.1` mph at every tick, `MER_300SLR_55`
`63.7` vs `62.7` mph, matching AWD/supercar launches on `VW_GolfR_10` and
`MCL_MP412C_11`), `0–10 mm` camera Y parity across `Normal`/`Bonnet`/`DriverEye`
(including open-top `MER_300SLR_55` Bonnet `1.018` vs `1.024 m` and
`MCL_MP412C_11` `DriverEye` `0.973` vs `0.973 m`), raised lit pop-ups on
`FER_512TR_91`, and full panel open/detach/side-impact damage on all 6 cars.

Candidate single template: 266 (Desanne). It is the best-documented car in
these notes. It has every standard role (4 doors, wings, bonnet, boot, both
bumpers, head lamp parts, mirrors, two exhausts, the 185 cluster) and no
animation blob, variant chassis or marker quirk. With `make_header` /
`make_record` / `derive_flags=True`, PR #1110 panel physics, and the
end-to-end opt-in `--host-free-hierarchy` flag wired across `forza2dsf`,
`port_car`, and `port_batch` (`src/dsfforza/convert/damage/hierarchy_gen.py`),
any 4-wheel Forza car now builds its entire UPVH + MODL skeleton from Forza
geometry + the 266 structural schema with zero blind header/record bytes, zero
dead `kind=0` MODL shadow parts, direct mirror mounting, and active markers
only. Validated offline across **721 / 721** cached FH1+FM4 cars (`0` failures,
`2,651` pure-X tilted panel OBBs), **24 / 24** diverse FH1+FM4 cars through
`install_host_free_hierarchy` -> `DamagePlan` -> `generated_lights` ->
`finalize_host_free_upvh` on single host `266` (`0` failures, `24/24` generated
lights), `render_compare diff` across 8 diverse archetypes (`0 drawn
differently, 8 alike`), and confirmed-runtime in paired headless VM runs `vm1-20261225-213755` (`default`) vs `vm1-20261225-214135`
(`--host-free-hierarchy`) across 5 diverse archetypes (`BMW_M5_12`,
`MER_300SLR_55`, `CHE_Express2500Cargo_05`, `FER_512TR_91`, `MCL_MP412C_11`;
see `hierarchy.md`, "Single-template host-free generator").

## Validation before replacing a donor

Exercise one part of the hierarchy at a time against the same donor build.

| Change | Failure to check | In-game check |
| --- | --- | --- |
| Generated type-17 leaves | Stale indices after edits, light ID overflow or lamps breaking with the wrong panel | `-Lights`, `-Damage -DamagePanels` and `-DamageSide` |
| Markers and collision | Four exhaust slots, changed PDL size or offsets, unresolved primitive flags | Exhaust, cockpit and chase views, kerb runs and side impacts |
| Panel tree | Slot order, missing MODL parts, hinge stack and glass attachment | Force doors open, damage each side and run `-GlassLadder` across body classes |
| Handling base | Loss of driving feel when replacing donor ratios with absolute predictions | Held-out tests on the 48 pairs and the launches and handbrake runs in [handling](handling.md) |

Out-of-order panel indices crashed `forceOpenPanels` in
`vm2-20261029-030631`. A door with flag +0x0C bit 0 and no part child
also crashed it on the Devon in `vm1-20261029-024550`. Before trying one
template across the roster, check exceptional layouts such as side doors,
convertible roofs, pop-up lamps and extra axles.

## Original offline light table experiment

The October prototype assigned parents by role. It supplied the two
missing reverse lamps on both the Shelby Series 1 and the Miata in
offline checks. Its VM run stopped before verification. The current
`tools/re/light_table_spike.py` replays the production planner. See
[generated light entries](lights.md#generated-light-entries) for the
paired builds, VM tests and remaining ownership conflicts.

## Open

1. The position consumers of roles 69–76 and 92, and activation of
   attachments 85/86 (#394).
2. ~~The 3-4% of records whose +0x0E/+0x10/+0x12/+0x2C differ from their (type,
   role) mode: what reads those words.~~ **Resolved (confirmed-static,
   2026-12-25):** see `upvh.md` and `upvh.subtree_masks` / `upvh.record_flags`.
3. PDL primitive flags, source hull coordinates and detached panel contacts.
4. ~~Whether MODL part boxes are used at runtime (culling?); ports keep the host's.~~
   **Resolved (confirmed-static, 2026-12-25):** unread on vehicles; 620
   unreferenced kind-0 MODL parts unreachable (`vehicle-model.md`).
5. VO3D p571..p593 (`FUN_00874B00`, `FUN_0088F630`) and the other blind
   parameters.
6. ~~Hinge `(limit, param)` and panel body `(mass, inertia)` derivation for the
   single-template UPVH generator.~~ **Resolved (confirmed-static, PR #1110 +
   wired into `hierarchy_gen.py`):** `panel_box_from_points`, `panel_body_mass`
   (`max(5 kg, 20 kg/m³ * V)`), `panel_box_inertia`, and `hinge_defaults`.
7. Remaining host-free follow-ups after the production default switchover:
   6-wheel vehicles (`dims.middle_axle`, e.g. FH4 6x6 trucks `MER_G63AMG6x6_14`
   and `HEN_Velociraptor6x6_18` — currently auto-falling back to legacy
   `host_select`), template `266` `MACO` shader slots, and fallback-only
   `VSRT` (`236`) / interior `N+1000` (`266`) paths. (UPVH/MODL generation,
   root collision hull, `s12`/`UV1` mesh fields, host-free licence plates, SSIC
   `VSCT`, `vehicleStats` metadata, VO3D synthesis, full `721/721` FH1+FM4
   roster validation, and FH4 4-wheel pipeline migration across `759` player
   cars are complete and enabled by default.)
