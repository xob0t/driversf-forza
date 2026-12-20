# Lamp groups with conflicting damage parents (#146)

This supersedes the whole-car fallback in [generated entries](lights.md#generated-light-entries)
from #836. It keeps the same source groups, including all LODs and the filtered
chase body. It changes allocation only. Never split an emitter by section,
LOD or damage pair. All of its triangles still use one s9 light byte.

## What can move (confirmed-static)

Driver 1.04 creates an object for each type-17 leaf at `0x8E82B0`.
`0x8E7AD0` reads the switch from that object's flags and `0x8E84A0` breaks
it with its parent. A borrower sees the owner's position, direction,
colour, variant, switch and break state. Its own requested flags in the
manifest can therefore be misleading. Compare the table row at the ID,
following the leaf's light index to find the row and its actual parent.
See [lamp objects](lights-re.md#lamp-objects-confirmed-static).

1. Resolve the same damage pairs as the geometry. Require a single
   MODL-backed part on every emitting triangle before assigning a new
   parent. A missing assignment or invalid single panel still prevents a
   rewrite. Different pairs make the group dependent on the donor.
2. Check the physical end of a proposed part. Role numbers come from
   vanilla MODL part bounds ([damage](damage.md), `damage/core.py`).
   Walk the 150 vanilla hierarchies, join each type-17 leaf to its direct
   parent and read the sign of the light's z at row +8 as in
   `lights.entry_places`. All lights on these parts agree with the part's
   end, with the following counts out of 2,179 entries.

   | End | Direct part role and count |
   | --- | --- |
   | Front | bonnet 4 (42), wings 33/34 (33 each), bumper 35 (130), structure 37 (101), headlights 50/51 (298 each) |
   | Rear | boot 5 (115), bumper 36 (131), hatch 124 (11) |

   The chassis holds 802 rear and four front entries. It can serve either
   end. A donor row's original z alone does not establish a damage error.
   Keep an emitter on its donor if its proposed part contradicts its end.
   This guards four rear tails on `CHE_Express2500Cargo_05` and
   `DOD_Durango_99`. They resolve to headlight parts 50/51. On the
   Express the same `glassLHL` section spans both ends and the two
   headlight parts descend from front structure 37. This does not correct
   the underlying section assignment (#842).
3. When any group depends on the donor, run `LampPlan.assign` once on the
   complete car. Retain each required slot owner once, with its original
   parent and effective switch. Retain its dependent borrowers on that
   entry. A proven owner needed by a mixed borrower cannot also get a new
   entry without duplicating the owner's flare. A proven borrower can
   leave, taking its own position, switch and parent. An unassigned mixed
   group stays unassigned. Preserve the existing car-wide daytime head
   decision. Recounting newly separated position rows in an early trial
   changed both tour bus head switches from 0x1D to 0x01.
4. Allocate dense IDs before geometry, native backing and cover binding.
   Numeric IDs can change. Preserve the owner's full row apart from the
   ID and check the parent by UID, role, transform slot and damage model.
   An assignment reason lists the **old** retained IDs. No independent
   groups means the original plan stays intact.

## Keeping whole IDs (confirmed-static)

The 32 shader colours include the zero sentinel. Above 31 groups, keep
the donor's partition of groups into IDs. Also keep it when two proposed
owners can both flare at the same float32 xyz. The tests at `0x8E65D0`
use masks `0x139C047C` and `0x45500` shifted by type minus one.
`0x8E68E0` can issue one sprite per lit eligible object, regardless of
which LOD its triangles came from ([draw distance](draw-distance.md)).
Equality is on the stored coordinates, with no distance tolerance.

In this path require a fully used donor table and no unassigned groups.
Keep every ID, owner, position, direction and flag. Move only an ID
whose users all agree on a proven parent, complete flags, side and end.
Keep even an incompatible ID unchanged while moving independent ones.
If no move is supported, leave the table alone.

* `KEN_T440_12`, host 197, has 46 groups on 16 IDs. Twelve IDs serving
  38 groups move to chassis 38. IDs 0–3 were already there. The 16 rows
  compare byte for byte by ID. This preserves the existing loss of
  individual flare origins.
* `BUS_TOUR_12`, host 246, has 30 groups on 14 IDs. A trial with 27
  entries created four exactly coincident pairs of types 0x03 and 0x18,
  both eligible under running lights. For example, IDs 14 and 18 had xyz
  (-1.27481925, -0.07616957, 4.72257423) and both faced -x.
  In the final table six IDs serving 16 groups move to the chassis.
  All 14 rows stay byte-identical by ID. No prioritisation of flares.

## Roster replay

Run `uv run python tools/re/light_table_spike.py survey <batch>` against
the completed 721-car `9e7c2aa0` donor batch. Match the original grouping
and switches, translate proven parts into the finished hierarchy by MODL
part and role, then rebuild in memory. The tool's before column is the
old donor batch. For a #836 baseline take the generated results for its
530 complete plans and the donor allocation for the other 191 cars.
The audit compares each retained owner and parent with the original
assignment patched at the replay placement, ignoring only the four ID
bytes. It checks all IDs and rows on the two cars keeping their partition.

All 721 signatures matched. The complete plans reproduced #836. The
191 previous fallbacks were replayed again after adding the flare check.
Only the bus changed in that pass. Local evidence in `out/replay.jsonl`,
`out/partial.jsonl`, `out/combined.log` and `out/compare-final.log`.
These are allocation and serialization checks, without a fleet mesh rebuild.

To reconcile the 500 conflicts in the #836 section survey, two
`HON_CRXsi_91` front tail groups have zero area on their finest LOD
(one triangle at LOD 2), so `drawn_lamps()` excludes them. At LODs 3
and 4 each has four triangles with a total area of 0.0022855 square
metres. Their classification and LOD choice are unchanged here.
Six conflicts belong to the unchanged 512 TR. The other
492, plus the four opposite-role tails above, account for all 496
groups requiring donor ownership across the rewritten cars
(`out/reconcile.log`). This includes the bus. The Kenworth has none.

| Metric | #836 | Partial allocation |
| --- | ---: | ---: |
| Table entries | 7,000 | 6,052 |
| Used IDs | 5,880 | 5,994 |
| Cars sharing IDs | 41 | 17 |
| Assigned to an opposite-end donor row | 5 | 0 |
| Unassigned fog groups | 32 on 19 cars | 0 |
| Unassigned reverse groups | 0 | 0 |

Of 187 mixed cars, 185 get 1,403 independent entries and 476 retained
owners. Thirteen retained owners on nine cars have a unique panel but
serve mixed borrowers. The bus keeps its partition. `FER_512TR_91` has
no independent group. Three empty plans also stay unchanged. Including
the Kenworth, 187 hierarchies change. Of those, 170 change size and
161 change at least one group's parent (661 previously assigned groups,
including 94 reverse). Net change before alignment is −136,512 bytes,
largest increase 864 bytes on `HYU_GenesisCoupe_13`. All 18,486 markers
remain reachable, no missing or stale light bits.

The 32 new fog assignments comprise six front and 26 rear groups.
The only changed effective switches among previously assigned groups
are 16 position lamps on seven cars. Ten previously borrowed headlight
switches and six borrowed tail switches. No brake or reverse switch
changed. The seven cars are `CHE_Express2500Cargo_05`, `FOR_MustangBOSS429_70`,
`FOR_Explorer_10`, `HYU_GenesisCoupe_13`, `PON_FirebirdTransAm_77`,
`DOD_ChargerRT_69` and `VIP_Viper_13`.

The two right front groups on the Express leave original rear
rows 4 and 5 but keep chassis 38. The Mustang's three groups leave
rows 2, 4 and 5 on chassis 38 for front structure 37. On `NIS_GTR_12`
the mixed front indicators retain the owners of 12/15 on headlights
50/51. Its positions move from those parts to bumper 35.

## Paired builds and runtime checks

Use `uv run dsff port_batch build --dsf out/vanilla/Install/dngvehicles.sp
--no-store --jobs 3` with one `--car` per row in this order. The first
pair is `out/before` (d486b5d2) and `out/final`. The second pair is
`out/base82` (82ef24b4) and `out/new82` (aae478df). All four builds
passed lint. The light plans, rows by ID and parent roles, slots and
models match across the rebase on both sides (`out/parity.log`).

| ID | Media | Entries before → after | Final IDs seen in full / exterior |
| --- | --- | ---: | ---: |
| 1 | CHE_Express2500Cargo_05 | 11 → 14 | 12 / 12 |
| 2 | FOR_MustangBOSS429_70 | 12 → 13 | 11 / 11 |
| 3 | NIS_GTR_12 | 17 → 14 | 14 / 14 |
| 4 | LEX_ISF_09 | 11 → 14 | 14 / 14 |
| 5 | MIN_Coopers_11 | 16 → 20 | 19 / 19 |
| 6 | BUS_TOUR_12 | 14 → 14 | 14 / 11 |
| 7 | MAZ_Miata_94 | 19 → 19 | 19 / 15 |
| 8 | KEN_T440_12 | 16 → 16 | 16 / 16 |
| 9 | FIA_500AbarthSS_10 | 14 → 15 | 15 / 15 |

`tools/re/light_table_spike.py check` found no missing table IDs,
mixed triangle bytes or invalid native cover slots across both pairs
(`out/check.log`, `out/check-final.log`, `out/check82.log`). Source LODs can have
groups absent from both emitted meshes. On the Mini, for example, the
mixed left reverse keeps donor 6, the proven right gets its own row,
and both rear fog groups gain IDs on rear bumper 36.

Idle `render_compare diff` in `out/rc/final` and `out/rc/rebased`
found the same two visual changes, both front lamps in day_lit.
The Express gains both running points (front3q 21.1%, front 18.0%).
The Mustang wing marker follows running (front3q 17.0%). The latter
raises a reference hue warning (#841). Its FH1 `slorange` setting
`SideLightsOrangeColor` (1, 0.5, 0) predicts a linear green/red of
0.21404. The actual common glow measures 0.214 on the port and 0.958
on the LampPlan-driven reference (`out/markers`). The slot colour is
white while the native backing uses the source colour. The other six
changed chunks render alike. The Miata is byte-identical.

**Confirmed-runtime on the IS F.** VM1 `vm1-20261220-212503` and
`vm1-20261220-213333` used `-Lights` with `out/probe.lua`, dark phases
off, headlights, running, reverse, left, right, fog, All, front hit and
rear hit. The facing copy gets the hits in reverse order. IDs 1, 2, 3,
4 and 8 completed 100 shots per build with 30 successful damage calls
each. The trial archive `out/after` has byte-identical Mustang, GT-R,
IS F and Kenworth chunks to `out/final`. The Express trial predates the
opposite-role guard. On the IS F, both inner boot lamps gain a red
response to fog alone (07b against 01b), stay on through All and the
front hit (08b, 09b) and disappear on the rear hit (10b). The prior
build kept both dark. In the 1600 by 900 frames the mean red minus
green in the left and right recesses (24 by 28 pixels, top left
629/645 and 940/645) was 8.2/9.6 off, 29.6/30.2 fog, 29.5/30.1 All,
29.7/30.4 front hit and 10.1/17.7 rear hit (`out/measure-fog.log`).
Before, the first four phases stayed at 7.9–8.0 / 8.5–8.6. The rear
hit also deforms the boot. This measures visible response, without
isolating individual break bits. The trial did not test distance sprites.

**Confirmed-runtime on the final allocation.** VM1 `vm1-20261220-215434`
and `vm1-20261220-215715` used `out/before` and `out/final`, IDs 1, 2
and 6, 24 shots and 18 successful damage calls per archive. In
`out/steady.lua` use four dark phases without a drive. Set All false
in each, then DaytimeRunning true in phases 2–4. Before switching
in phases 3 and 4 call `GameVehicleResource.applyDamage` on the
player and both copies with damage 0.3, overridePlayerOnlyDamage true
and local point (0, 0.5, z, 1). Use z +2.2 then −2.2 for the player,
the reverse order on the facing copy. Hits accumulate. Paint varies
on the copies. Compare each lamp against its own off and running
phases. Both captures per phase agree (`out/steady-measure.log`).

* Mustang facing copy, two lower front lamps. Mean red in the screen
  left/right boxes (380,441)–(401,453) and (494,441)–(516,453)
  on 01b through 04b was 73/75, 107/113, 72/111, 67/64 before and
  68/71, 105/103, 104/108, 64/60 after. The old screen-left lamp
  disappears after the rear hit alone. Both survive it on the new
  front structure and disappear after the front hit.
* Express facing copy, front positions. In boxes (398,478)–(421,497)
  and (537,477)–(569,496) the old mean red stays at 57–58 through
  the rear hit. The new means are 58/58, 68/71, 59/57 and 61/57.
  The new running points disappear after the rear hit. Both
  positions resolve to chassis 38 across LODs. The images do not
  distinguish a broken chassis lamp from damage to backing or cover.
  Moving the entry to a different part would contradict the current
  geometry assignment. On the player, a front hit visibly displaces
  both rear lens assemblies **in both builds** (#842).
* The tour bus looks alike in both runs. The player bus occludes
  part of the facing copy. This comparison cannot resolve every
  position lamp or exclude changes at distance.
