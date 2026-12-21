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

   The chassis holds 802 rear and four special front entries. See
   [front lamps on the chassis](#front-lamps-on-the-chassis) below.
   A donor row's original z alone does not establish a damage error.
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
   decision. In an isolated check on the tour bus, recounting all
   27 proposed owners would change both head switches from 0x1D to
   0x01. Neither the 14-row donor nor the final bus makes this change.
4. Allocate dense IDs before geometry, native backing and cover binding.
   Numeric IDs can change. Preserve the owner's full row apart from the
   ID and check the parent by UID, role, transform slot and damage model.
   An assignment reason lists the **old** retained IDs. No independent
   groups means the original plan stays intact.

## Front lamps on the chassis

**Confirmed-static.** Of the 806 vanilla type-17 leaves directly on
chassis 38, the only four facing forward by z are a roof siren on
Cop Car 06 (type 0x0E), a roof clearance light on Van 07 (0x12)
and two side indicators on Bus 01 (0x04/05). No head, ordinary position
or fog light uses this path at the front. The chassis can be an
*ancestor* of a front lamp through front structure 37. Attaching
the leaf directly to 38 removes those intervening damage states.

**Rejected trial.** The first allocation followed a unique chassis
assignment even at the front. Express and Kenworth lost visible
front lamps after a rear hit in `vm1-20261220-213333`, unlike the
donor controls in `vm1-20261220-212503` (08b to 09b on the facing copy).
The Express running points in `vm1-20261220-215715` did the same.
The front geometry itself still resolves to 38. An unambiguous mesh
assignment alone cannot justify changing the lamp's damage parent.

For a front group resolving to chassis, look up the actual donor
leaf by ID, including when it was borrowed. Keep that parent when it
is a front part or an unlabelled child under a front part. For example,
the Explorer DRL indicators keep the exact role-0 children of 37.
Do not substitute the ancestor. Keep independent source switches and
positions for these groups. On the Express this gives both position
lamps separate running switches on the original headlight parent of
ID 8. The right head and both positions still break with part 50,
including on the opposite side. Side-specific ownership is unresolved.

If there is no supported front path, leave the previous assignment
in place. On a mixed car keep the donor owner, on a complete car keep
the #836 generated entry. This avoids introducing a mirror parent or
losing a generated fog lamp. It leaves the following cases open.

| Car | Front groups that remain on 38 | Reason |
| --- | --- | --- |
| `CHE_Express2500Cargo_05` | Right indicator and DRL indicator | Donor rows 5 and 4 are rear rows on 38 |
| `BUS_TOUR_12` | Both heads | Donor rows 0 and 1 on 38 were side indicators |
| `KEN_T440_12` | Centre position | Original roof clearance row 2 on 38 |
| `FOR_F350SuperDuty_08`, `VW_Beetle_04` | Both heads on each | Donor rows on mirrors 40/41 |
| `VOL_XC70_12` | Both front fog lamps | No donor rows |

The `AUD_A4Avant_04` is mixed. Its two heads retain the previous
mirror owners 40/41, also unresolved. No physical panel is edited.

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

* `KEN_T440_12`, host 197, has 46 groups on 16 IDs. Only rear IDs 4–9
  serving 20 groups move from bumper 36 to chassis 38. IDs 0–3 were
  already there. The rejected trial also moved 18 front groups on
  IDs 10–15 off bonnet 4 and headlights 50/51. The revision keeps
  these six parents. The 16 rows compare byte for byte by ID.
  The loss of individual flare origins remains.
* `BUS_TOUR_12`, host 246, has 30 groups on 14 IDs. A trial with 27
  entries created four exactly coincident pairs of types 0x03 and 0x18,
  both eligible under running lights. For example, IDs 14 and 18 had xyz
  (-1.27481925, -0.07616957, 4.72257423) and both faced -x.
  Retaining the original front parents rules out the last six moves.
  The entire 14-row donor plan stays intact, including rear positions
  borrowing a tail switch. No prioritisation of flares.

## Roster replay

Run `uv run python tools/re/light_table_spike.py survey <batch>` against
the completed 721-car `9e7c2aa0` donor batch. Match the original grouping
and switches, translate proven parts into the finished hierarchy by MODL
part and role, then rebuild in memory. The tool's before column is the
old donor batch. For a #836 baseline take the generated results for its
530 complete plans and the donor allocation for the other 191 cars.
The audit compares each retained owner and parent with the original
assignment patched at the replay placement, ignoring only the four ID
bytes. `front_to_chassis` compares the final parent role of every
assigned front group against #836. `front_on_chassis` also counts
existing assignments. An original row's z sign is a separate metric.

The old manifest matches 720 current signatures. The survey reports
the mismatch on `AST_Cygnet_11`. For this replay regenerate its donor
assignment with the #845 rear centre stop (four triangles, ID 8,
0x02060001 instead of 0x18060000). Both sides still have seven
generated entries. On all 721 compare the current source plan with
the guard disabled and enabled. Repeating with #843's five traffic
substitutions gave identical audit results. Evidence in
`out/front844.jsonl`, `out/rev844.jsonl`, `out/rev844b.jsonl`,
`out/stats844.log` and `out/compare844.log`. These are allocation and
serialization checks, without a fleet mesh rebuild.

To reconcile the 500 conflicts in the #836 section survey, two
`HON_CRXsi_91` front tail groups have zero area on their finest LOD
(one triangle at LOD 2), so `drawn_lamps()` excludes them. At LODs 3
and 4 each has four triangles with a total area of 0.0022855 square
metres. Their classification and LOD choice are unchanged here.
Six conflicts belong to the unchanged 512 TR and eight to the bus.
The remaining 484 plus the four opposite-role tails and four
unsupported front paths (Express and A4) account for 492 groups on
the 185 cars with partial allocation. The Kenworth has no mixed panels.

| Metric | Master | Revised allocation |
| --- | ---: | ---: |
| Table entries | 7,000 | 6,052 |
| Used IDs | 5,880 | 5,994 |
| Cars sharing IDs | 41 | 17 |
| Assigned to an opposite-end donor row | 5 | 2 |
| Front groups directly on chassis 38 | 156 | 11 |
| Unassigned fog groups | 32 on 19 cars | 0 |
| Unassigned reverse groups | 0 | 0 |

Of 187 mixed cars, 185 get 1,399 independent entries and 480 retained
owners. Thirteen retained owners on nine cars have a unique panel but
serve mixed borrowers. The bus keeps its partition. `FER_512TR_91` has
no independent group. Three empty plans also stay unchanged.

In the rejected trial 75 front groups on 13 cars newly moved to
38. Of those, 71 came from named front roles, two from role 0 under
37 and two from mirrors. The revision introduces zero such moves.

| Former fallback car | Rejected moves to 38 | Old direct roles |
| --- | ---: | --- |
| AST_007_AMRLola_09, AST_6_AMRLola_11 | 2 each | 4 |
| AUD_A4Avant_04 | 6 | 40, 41, 50, 51 |
| AUD_RS4_06 | 1 | 50 |
| BUS_TOUR_12 | 16 | 50, 51 |
| CHE_Express2500Cargo_05 | 6 | 50, 51 |
| FER_Enzo_02 | 2 | 4 |
| FOR_Explorer_10 | 6 | 0, 50, 51 |
| KEN_T440_12 | 18 | 4, 50, 51 |
| LOT_Eleven_56, MAZ_RoadsterMazdaspeed_01 | 2 each | 37 |
| TOY_CorollaDX_95 | 2 | 50, 51 |
| TOY_Prius_11 | 10 | 33, 34, 50, 51 |

Of the 530 complete cars, 48 already had front groups directly on
38 (151 groups). A panel-only count gives 49, including the Kenworth
with 19 such groups but no room for a complete plan. The revised
allocation restores 145 supported parent paths across those 48
cars. All 530 keep identical IDs, rows by ID, switches and ownership
of shared groups. None has a pair of flare-eligible owners at the
same stored position. The revised partial plans also have none.

Including the Kenworth and the 48 complete cars, 234 hierarchies
change. Of those, 170 change size and 205 change at least one group's
parent (731 previously assigned groups, including 94 reverse).
Net change before alignment is −136,512 bytes,
largest increase 864 bytes on `HYU_GenesisCoupe_13`. All 18,486 markers
remain reachable, no missing or stale light bits.

The 32 new fog assignments comprise six front and 26 rear groups.
The only changed effective switches among previously assigned groups
are 16 position lamps on seven cars. Ten previously borrowed headlight
switches and six borrowed tail switches. No brake or reverse switch
changed. The seven cars are `CHE_Express2500Cargo_05`, `FOR_MustangBOSS429_70`,
`FOR_Explorer_10`, `HYU_GenesisCoupe_13`, `PON_FirebirdTransAm_77`,
`DOD_ChargerRT_69` and `VIP_Viper_13`.

The two right front groups on the Express retain the owners of rear
rows 4 and 5 on chassis 38. The Mustang's three groups leave
rows 2, 4 and 5 on chassis 38 for front structure 37. On `NIS_GTR_12`
the mixed front indicators retain the owners of 12/15 on headlights
50/51. Its positions move from those parts to bumper 35.

## Paired builds and runtime checks

Use `uv run dsff port_batch build --dsf out/vanilla/Install/dngvehicles.sp
--no-store --jobs 3` with one `--car` per row in this order. Compare
`out/master844` (ff75184d), `out/rejected844` (unguarded trial) and
`out/guard844`. Repeating the pair in `out/master844b` (74f5ab62)
and `out/guard844b` (ca9d939a) reproduced every work chunk and
both archives byte for byte (SHA-256 prefixes 3870002D and 50554221).
All builds passed lint.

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
| 10 | PAG_Huayra_12 | 12 → 12 | 8 / 12 |
| 11 | AST_One77_10 | 12 → 12 | 11 / 10 |
| 12 | AUD_A4Avant_04 | 17 → 15 | 15 / 15 |

`tools/re/light_table_spike.py check` found no missing table IDs,
mixed triangle bytes or invalid native cover slots across the three
archives (`out/check844.log`). All 12 cars have identical s9 bytes and
lamp rows by ID between the rejected and revised builds. Against
master, IDs can split vertices. On IDs 4, 5 and 9 the vertex buffers
differ in length or order. Comparing triangles by their three positions
and s9 bytes 0 and 1 gives no difference on either mesh. The other
nine cars match these bytes directly (`out/geometry844.log`,
`out/tri844.log`). Source LODs can have
groups absent from both emitted meshes. On the Mini, for example, the
mixed left reverse keeps donor 6, the proven right gets its own row,
and both rear fog groups gain IDs on rear bumper 36.

Idle `render_compare diff` in `out/rc/guard844` found two visual
changes, both front lamps in day_lit.
The Express gains both running points (front3q 21.1%, front 18.0%).
The Mustang wing marker follows running (front3q 17.0%). The latter
raises a reference hue warning (#841). Its FH1 `slorange` setting
`SideLightsOrangeColor` (1, 0.5, 0) predicts a linear green/red of
0.21404. The actual common glow measures 0.214 on the port and 0.958
on the LampPlan-driven reference (`out/markers`). The slot colour is
white while the native backing uses the source colour. The other nine
changed chunks render alike. The bus is byte-identical.

**Confirmed-runtime on the IS F.** VM1 `vm1-20261220-212503` and
`vm1-20261220-213333` used `-Lights` with `out/probe.lua`, dark phases
off, headlights, running, reverse, left, right, fog, All, front hit and
rear hit. The facing copy gets the hits in reverse order. IDs 1, 2, 3,
4 and 8 completed 100 shots per build with 30 successful damage calls
each. These early archives, `out/before` and `out/after`, predate the
front chassis correction. For the IS F their lamp rows, parent roles,
slots and models match the revised pair (`out/subset844.log`).
On the IS F, both inner boot lamps gain a red
response to fog alone (07b against 01b), stay on through All and the
front hit (08b, 09b) and disappear on the rear hit (10b). The prior
build kept both dark. In the 1600 by 900 frames the mean red minus
green in the left and right recesses (24 by 28 pixels, top left
629/645 and 940/645) was 8.2/9.6 off, 29.6/30.2 fog, 29.5/30.1 All,
29.7/30.4 front hit and 10.1/17.7 rear hit (`out/measure-fog.log`).
Before, the first four phases stayed at 7.9–8.0 / 8.5–8.6. The rear
hit also deforms the boot. This measures visible response, without
isolating individual break bits. The trial did not test distance sprites.

**Confirmed-runtime on the rejected trial.** VM1 `vm1-20261220-215434`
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
  On the player, a front hit visibly displaces
  both rear lens assemblies **in both builds** (#842).
* The tour bus looks alike in both runs. The player bus occludes
  part of the facing copy. This comparison cannot resolve every
  position lamp or exclude changes at distance.

## Isolating the chassis assignment in game

Use `tools/wsb/run-series.ps1 -Vm -VmId 1 -Lights` with the master,
rejected and revised archives in that order. IDs 1, 8, 10 and 2,
1600 by 900, three seconds per shot. In `out/guard844.lua` repeat
the same damage calls as above. The five dark phases are off,
DaytimeRunning, All, All after the first hit and All after the second.
On the facing copy compare 03b with 04b for the rear hit, then
05b for the additional front hit. Deformation and lens movement
can obscure a lamp in the last frame. Compare both captures within
each phase. Indicators can blink in All.

**Confirmed-runtime.** Master `vm1-20261220-223344`, rejected
`vm1-20261220-223711`, revised `vm1-20261220-224737`. All three
completed 40 shots and 24 successful damage calls per archive.
For the Express take mean green in 16 by 16 boxes centred at
(416,471) and (545,470) in the 1600 by 900 frame. From All to the
rear hit the master pair goes from 85/86 to 86/87, the rejected
pair from 85/85 to 58/52 and the revised pair from 86/87 to 86/87.
Both headlamps and the independent running points remain visible
in the revision. The rejected pair loses both headlamps and running
points. This does not establish correct indicator breakage.

The player truck obscures one Kenworth headlamp. For the visible
one, camera height varies. Peak green inside (415,541)–(448,586)
goes from 238 to 238 on master, 238 to 168 in the rejected trial
and 239 to 238 in the revision. The bright disc disappears after
the rear hit only in the rejected build. It also disappears after
the subsequent front hit in the revision.

The Huayra tests a complete plan. The four front groups move
from chassis 38 back to bonnet 4 with no change to the table by
ID. In 16 by 16 boxes centred at (397,402) and (546,401), mean
green goes from 71/70 to 64/62 on master, 72/70 to 66/63 in the
rejected trial and 71/68 to 71/68 in the revision. Only the
revision keeps the front points through the rear hit. The front
hit still extinguishes them. Measurements use the second capture
per phase (`out/measure844.log`). These are observations of the
drawn lights. They do not isolate individual damage bits.

## Separating non-headlight markers on mixed FH1 assemblies (#847)

**Confirmed-static.** After #842 split mixed FH1 lamp sections at `z = 0`,
every forward triangle in a mixed section (`taillight*`, `glass*TL` / `glass*HL`
holding both ends) still went to headlight roles 50/51 (`DamagePlan._assign_side_tris`).
Across the 150 vanilla vehicles in `dngvehicles.sp`, DSF mounts non-headlight
forward lamps on their physical body panel rather than headlights 50/51:
20 vanilla vehicles (including F350 host 252) mount mirror indicators on
mirrors 40/41; Van 07 (Kenworth host 197) mounts roof clearance lamp `0x12`
on chassis 38; Bus 01 (tour bus host 246) mounts forward flank indicators
`0x04`/`0x05` on chassis 38; 33 vanilla cars mount side repeaters on front
wings 33/34; and 130 front lamps mount on front bumper 35.

**Physical mount rule (`damage/plan.py`):**
1. At the finest body LOD, build connected components (`lights.CLEAR_PIECE_SNAP`
   = 1 mm) across mixed and headlight (`headlight*`, `glassLHL`, `glassRHL`)
   sections (`_head_assembly_boxes`), seeded from emitting `HEAD` triangles
   (`FH1_HEAD_EMITTERS | {"fullbeam"}` when FH1 emitters exist, else
   `TECHNIQUE_FUNCTION == HEAD`) and closed transitively over exact 3D AABB
   overlap so floating bulbs, reflectors, bezels and covers inside a headlamp
   housing stay with the headlamp.
2. Build an exterior mounting surface database (`_mount_surface_db`) from
   finest-LOD non-mixed exterior sections (excluding `interior`, `steering_wheel`,
   `cagerace`, `seat*`, `undercarriage*`, and window glass role 8) using their
   final `DamagePlan` panel assignments. Using finest-LOD surfaces across all
   LODs keeps coarser LODs consistent when mirrors/bumpers drop or coarse body
   triangles shift panels (e.g. `NIS_Leaf_11` LOD 3–4 wings).
3. For each forward connected component in a mixed lamp section at any LOD
   (`_assign_mixed_front`): if its AABB overlaps any headlamp assembly box,
   keep the normal left/right headlight split (`50/51`). Otherwise find its
   physical mounting panel via exact point-to-triangle distance to the exterior
   surface database (`_nearest_mount_panel`, reusing `MOUNT_TOUCH = 0.02` m and
   `MOUNT_REACH = 0.06` m from `_mirror_mount`). If that panel's role is not
   in `{37, 50, 51}` (`front structure` is the hierarchy parent of headlights
   `50/51`), assign the component to that mounting panel; otherwise keep it on
   the headlight split.

**Roster survey (734 cached cars: 178 FH1 + 556 FM4):**
- 0 non-mixed cars change (0 non-mixed headlight sections touch mirrors or
  span cab/side markers).
- 20 cars have `_mixed_lamps()` non-empty (all FH1); **10 cars change** and
  the other 10 mixed cars (including `CHE_Express2500Cargo_05`, `DOD_Durango_99`,
  `FOR_FocusZX4_05`, `FOR_TaurusSHO_10`, `GMC_YukonXL_01`, `HON_CRXsi_91`,
  `TOY_Camry_07`, `TOY_CorollaDX_95`, `TOY_RAV4Sport_04`, `VW_RabbitGTI_84`)
  have 0 triangles moved:

| Car | Host | Forward mixed tris moved (`50/51 -> target`) | Light entries moved (`50/51 -> target`) |
| --- | ---: | --- | --- |
| `FOR_F350SuperDuty_08` | 252 | 264 (LOD 1–3) -> mirrors 40/41 | 4 (indicator L/R, position L/R) -> mirrors 40/41 |
| `VOL_XC70_12` | 203 | 74 (LOD 1–3) -> mirrors 40/41 | — |
| `KEN_T440_12` | 197 | 208 (LOD 1–3) -> chassis 38 (5 roof, 2 cab fender, 6 box) | — (centre roof position resolves cleanly to 38; donor partition kept) |
| `BUS_TOUR_12` | 246 | 96 (LOD 1–4) -> chassis 38 (6 forward flank markers) | — (donor partition kept) |
| `AUD_A4Avant_04` | 136 | 56 (LOD 1–2) -> wings 33/34; 144 (LOD 1–5) -> front bumper 35 | 2 (front fog L/R) -> front bumper 35 |
| `NIS_Leaf_11` | 127 | 72 (LOD 1–4) -> wings 33/34 | 2 (wing repeater L/R) -> wings 33/34 |
| `TOY_Prius_11` | 128 | 694 (LOD 1–5) -> front bumper 35 | 4 (fog L/R, indicator L/R) -> front bumper 35 |
| `VW_Beetle_04` | 258 | 457 (LOD 1–5) -> front bumper 35 | 4 (indicator L/R, position L/R) -> front bumper 35 |
| `CHR_PTCruiser_04` | 127 | 122 (LOD 1–5) -> front bumper 35 | — |
| `FOR_Explorer_10` | 203 | 47 (LOD 2–5) -> front bumper 35 | — |

**Paired builds and `render_compare diff`:** Built 6 cars with `--port="--damage"`
before (`out/before847`, `d937c1e2`) and after (`out/after847`, `df1dd1dc`):
`FOR_F350SuperDuty_08`, `KEN_T440_12`, `BUS_TOUR_12`, `AUD_A4Avant_04`, and
controls `BMW_M5_12` (non-mixed) and `CHE_Express2500Cargo_05` (mixed). All 6
passed lint and `damage check` (0 problems). Both controls have byte-identical
`.chnk` files; the 4 changed cars report identical intact renders in
`render_compare diff` (`out/rc/marker-damage-847`: 4 changed, 0 drawn differently,
2 unchanged). UPVH headlight rigid-body centres move back onto the physical
headlamps (`FOR_F350SuperDuty_08` z 1.917 -> 2.648 m, `BUS_TOUR_12` z 4.715 ->
7.357 m, `KEN_T440_12` role 51 z 3.509 -> 5.290 m; role 50 still includes Forza's
origin placeholder octahedron in non-mixed `glassLHL`).

**Confirmed-runtime (VM):**
- Damage + panel removal + side hits (`vm1-20261221-053350` before vs
  `vm1-20261221-054137` after, IDs 1–5, `-Palette 0 -Damage -DamagePanels
  -DamageSide -Views 'grille+lit,wheels+lit'`): on `KEN_T440_12` (`grille+lit`),
  the cab fender marker pulled off the fender with headlight 50 before and stays
  flush on `chassis 38` after (and cab roof/box markers remain seated on the
  chassis); on `BUS_TOUR_12` (`grille+lit`), all three forward left-flank side
  markers vanished with headlights 50/51 before and stay seated on `chassis 38`
  after; `AUD_A4Avant_04` and `BMW_M5_12` deform and detach cleanly.
- Front impact on `FOR_F350SuperDuty_08` (`vm1-20261221-055506` before vs
  `vm1-20261221-055719` after, ID 1, `-Palette 0 -Views 'grille+night,
  grille+night+hitfront,grille+lit+hitfront'`): before, `hitfront` crushed the
  front and extinguished the mirror marker (parented to headlight 50); after,
  the mirror marker stays lit and seated on mirror 40 while the headlights break.
