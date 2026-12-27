# FH4 driving views

## Source masks (confirmed static)

The pinned ForzaTech reader d126767b, scripts/carbin_importer.py:72–73,
1466–1472, 2082–2085 and 2304–2319, names the CarScene draw groups
0x01 exterior and 0x02 cockpit. These are independent of the LOD mask.
Test a single requested LOD bit in both the attachment and mesh mask.
Require a material and render pass bit 0x10. Only exclude blur bit 0x04
on wheels and tyres. Glass also uses this bit, with pass 0x1c.

The mesh suffix agrees with the mask on all 3,201 material-bearing
meshes sampled from the I-PACE, RX-7 and Morgan three-wheeler.
The 219 attachment masks agree with the model header and union of
mesh masks. Bit zero is SLOD, followed by LOD0 through LOD5. An
_LODS0 mesh is one mesh shared between SLOD and LOD0. Requesting
both bits also superimposes separate versions of the same assembly.
On the I-PACE the shared steering wheel geometry has 534 triangles,
with another 18,468 only at SLOD and 10,692 only at LOD0.

In FH4 media/renderscenarios.zip, PC/Global.xml CarFocusLODMinMax
allows levels 0–5 on Ultra and PC/PlayerLOD0.xml allows 0–5 at all
qualities. CarDrawAutovista is disabled globally and enabled in
PC/Homespace.xml. This supports LOD0 as the finest numbered driving
level. It does not prove the exact level selected by a running FH4
camera, nor that SLOD is never used.

## Stock coverage

The header survey in `out/fh4-scene-audit` uses all 759 stock player
specifications. For each stock attachment intersect its LOD mask with
each material-bearing mesh on pass bit 0x10, then count cars having the
given group and part. Exclude wheels, control arms, plates and tyres.
The counts below are before material conversion or visibility culling.

| Cockpit group | SLOD | LOD0 | LOD1 | LOD5 |
| --- | ---: | ---: | ---: | ---: |
| Dash | 759 | 759 | 759 | 19 |
| Steering mesh prefix | 758 | 759 | 759 | 9 |
| Pillar | 727 | 727 | 28 | 8 |
| Gauges | 705 | 705 | 2 | 0 |
| Door jamb prefix | 690 | 687 | 21 | 4 |
| Mirror base prefix | 514 | 514 | 494 | 68 |

669 cars have separate SLOD-only versus LOD0-only cockpit draws
when comparing these two levels. On 137 cars at least one cockpit
LOD0 draw is missing from the exterior group at the same level.
Compared with the old coarse exterior LOD5 shell, 446 cars have a
mirror base prefix and 683 a door jamb prefix in cockpit LOD0 that
the shell lacks. These counts flag lost part names. A coarse mesh
may combine parts, so they do not count visible holes.

## DSF view assembly

DSF selects one vehicle entry for the view (1.04 0x8a8a50 and
0x8a8bb0, [vehicle model](vehicle-model.md)). The driver sees kind 1
mask 64 without an exterior over it. Import the cockpit draw group at
LOD0, including the panels in that group. Use DSF's existing head
visibility culling, glass links, instruments and animated pop-ups.
The disc fallback shell and headlight exclusion would reintroduce
unselected exterior meshes or remove selected cockpit panels.
For glazing selection and remaining unsupported layers see
[driver glass](fh4-glass.md#driver-glass-and-paired-panes-confirmed-static).
In particular, total internal reflection overlays and unsupported
alpha passes are not drawn as opaque cockpit trim. The separate
carMirrors program identifies the reflecting surface. Use the wing
mesh side, since both I-PACE mirrors share ID41_mirrorleft, and the
rearviewMirror mesh for the centre. DSF supplies the same dynamic
cubemap material as the 147 vanilla interiors. This is not a live
rear camera.

Kind 2 mask 2 supplies chase and garage. Use the exterior group's
own LOD0 cabin. Substituting the driver group drops outward-visible
parts (755 exterior seat groups versus 705 cockpit seat groups).
Keep DSF traffic masks 4/8/16 on the existing LOD3/4/5 ladder and
mask 1 on its far hull. That hull also draws as a shadow. The
source exterior has platform geometry at every numbered level on
all 759 cars. There is no measured FH4 camera distance that implies
a change to DSF's transitions. See [draw distance](draw-distance.md).

## I-PACE isolation

In `out/ipace-check`, the previous driver entry retains both mirrors
and door cards but the selected outer shell has only six triangles
per front door. The inner trim alone in `trim` restores an outline
without the mount. The detailed door experiment in `doors` restores
the divider but leaves glass from another level. The group-based
assembly in `final` includes both mounts, window frames, wipers and
the actual inward-facing glass together. The driver view retains
55,801 of 101,232 triangles after culling. Its kind 1 MDXN is
0x440800. The blank digital display is a separate issue (#935).


## Fender backing (confirmed static, #966)

The stock Integra has a black inner return on the front wheel arch.
Its `Fenders` attachment stores the painted skin and the return in
separate meshes. Dropping the latter leaves 145 transparent pixels in
the 800 × 450 clean front control after the winding correction (#968).
Feeding the whole return into body segmentation changes both wing
swings, hinges 9 and 10 and 93 of the 3,200 PDL bytes.

Read only stock root fender attachments with the exterior bit and
matching mesh and attachment LOD. Require unskinned root draws, a
single `fenders_a_LOD*` name, opaque pass 0x11, the exact unsuffixed
`backfacingGeo` material (case insensitive), paint flags zero and
`simplediffuse`. Across 759 stock player scenes, the material stem
alone occurs with 32 shaders. The narrow filter gives 1,603 meshes on
371 cars. In `simplediffuse.shaderbin`, CBMP at 0x614 maps 0x57C321A6
to byte 0. The PC CarLightScenario pixel program reads the clean RGB
with `mov r7.xyz, CB0[0][0].xyzx` (disassembly line 677). It has no
discard and gets output alpha from CB3. The type 1 constant gives
sRGB 0 on 1,569 meshes and 15 on 34. Reuse the matching chassis atlas
swatch after the ordinary nodamage conversion. Skip missing cells.

Keep the source index components separate, as for the authored shut
lines in `damage.md`. Match boundary edges by exact endpoint positions
against the same attachment and LOD. Each contact must have one
oppositely wound painted neighbour. Require every contacted triangle
to have the same existing body panel assignment. The Integra has two
41-triangle returns with 33 such edges each. Each adjacent 28-triangle
piece touches a wing on 22 edges and the front structure on three.
Leave both mixed pieces out. The eight-triangle pieces touch only the
undercarriage. Other attachments can meet the fender at a shut line.
Their transforms remain independent.

Append to the owner's draw list after assignment, seam inference and
box collection. Bake the extra vertices against the original body,
then use the owner's ordinary s9, s12 and normal delta path. Keep
the original sections for cabin AO, hinges, collision and shadows.

The source sheets in `out/coverage966/bound/grid-*.png` cover all 302
cars with paint contacts at the four standard packed levels. A separate
cross-check located the contacted source triangles in older fleet
chunks by their ordered packed positions, allowing for the report's
four-decimal translation rounding. Of 6,300 pieces, 5,534 had a single
stored s9 pair on 294 cars, 760 were mixed and six unresolved. This
estimates ownership only. Host choice, the uncollapsed panel assignment
and atlas availability still matter in a current conversion.

Matched offline builds in `out/coverage966/bound/{master,verified}`
give these extra part-0 triangles by mask. All four other controls
(Bel Air, RX-7, I-PACE and DS23) have byte-identical chunks.

| Car | Clean 2 | Full 4 | Full 8 | Full 16 |
| --- | ---: | ---: | ---: | ---: |
| ACU_IntegraR_01 | 82 | 4 | 10 | 6 |
| HOL_HSVGTS_14 | 102 | 78 | 48 | 14 |
| FOR_Hoonicorn_65 | 82 | 19 | 51 | 0 |

The Integra fills 143 of 145 clean front pixels. The remaining two,
rear gaps and coarser front gaps still need separate evidence. The
HSV gains 1,177 front pixels at mask 2 and 921 at mask 4. All seven
retain original packed triangle vertex bytes, UPVH including PDL,
swings and cockpit AO. In a synthetic 25° rotation about the packed
wing hinges and a separate full s12 crush, all 66 Integra and 74 HSV
clean fender contacts stay coincident. The separate sill and bumper
edges can part during these tests. See `stress966.log`, `seams966.log`
and `packed-final.log` under `out/coverage966`. No runtime claim.

### Front structure returns (confirmed static, #966)

Some stock fender linings run from paint across the frame to the
undercarriage. On the E30 at mask 4 the draw splits into four index
components. Two eight-triangle pieces each touch seven frame edges.
An 18-triangle piece touches 14 paint edges and a 24-triangle piece
touches six `undercarriage_001` edges. Ten reversed edges join the
pieces. All 34 original neighbours belong to (0,12) on host 205,
the UPVH front structure (role 37). The paint rule already draws
18 of the 58 triangles. The missing 40 close the lower grille seam.

Use the same stock draw and colour checks as above. Join only whole
opposite edges within one draw and LOD. Count all selected source
faces in that attachment, including skipped draws. Require one
incidence in each direction on every edge, including internal edges.
Before joining, every edge-connected island of every index piece
must have a direct contact. After joining, each island must touch
paint (`body_fh4`), `fenders/frame` and `fenders/undercarriage` or
`undercarriage_001`. Both trim materials map to `dsf_trim_art`, so
check the original names as well as the converted materials. A
point contact cannot transfer evidence. Require every original
contact to agree on one existing role-37 panel before slot collapse.
Count the votes of paint-only pieces and leave their drawing to the
original rule. Keep the late attachment and existing atlas swatch.

The broad draw scan of 759 scenes found 372 cars before checking
packed levels and whole attachments. Of 16,977 index pieces, grouping
by full edges gave 2,452 groups with free edges on 335 cars. Only 29
groups on 12 cars had all three materials and direct contacts on
every piece. Both Elise GT1 groups have extra incidences. Of the
remaining 27, 16 have mixed owners and one is entirely chassis.
The ten accepted groups add 427 part-0 triangles on stock hosts.

| Car | Host | Slot, model | Clean 2 | Full 4 | Full 8 |
| --- | ---: | --- | ---: | ---: | ---: |
| BMW_M3E30_91 | 205 | 0,12 | 0 | 40 | 32 |
| FER_355Berlinetta_94 | 176 | 0,11 | 0 | 10 | 0 |
| FUN_F9_18 | 300 | 0,13 | 0 | 12 | 11 |
| MG_MGA_58 | 179 | 0,13 | 71 | 24 | 16 |
| NIS_SilviaSpecR_00 | 229 | 0,12 | 119 | 0 | 0 |
| BUG_EB110SS_92 | 211 | 0,13 | 92 | 0 | 0 |

At 800 × 450 and 7° pitch the E30 fills 118 and 96 background
pixels head-on. The added lining is first in stock body depth on
the DSF grid for 108 and 90 respectively. Omitted bumper lining
lies ahead of the rest. The F355 at mask 4 gains ten triangles
beside six already drawn. At ±36.5° yaw each side loses four visible
headlight pixels. The original fender lining is first on all eight
rays, at least 47.835 mm ahead of the packed lamp before rounding
and 47.717 mm ahead on the DSF grid. The level front view retains
217 pixels per headlight. No other car changes visible lamp IDs in
the eleven test views per mask. The E30 clean return and the F355
at masks 8 and 16 contain pieces with no direct contacts.

Offline packed checks at rest, half and full s12 keep 395 edges on
the original owner and 443 internal joins coincident. None of the
six owners has a hinge. The Silvia also has 105 reverse matches
to other panels **after** rounding. They can separate by 188.664 mm
at full s12. They supply no source contacts. All six retain the
original triangle records, cockpit, UPVH including PDL, lamp IDs
and submodel counts. Total chunk growth is 20 KiB. See
`out/fenders966/{types,audit,movement,angles}.log`, `owner*.log`,
`paired-*.log`, `proofalias-*.log` and `bound/{glass-base,glass-new}`.

The 1985 RX-7 still has mixed wing and chassis assignments even
within the 72-triangle side of each clean arch split. The other 24
triangles touch only the chassis. The 458 at mask 8 has seven and
ten free edges as well as mixed contacts. Leave both open. See
`stock.log`, `loss.log` and #966 for the host seam and side views.

### Front structure ownership after the host-free default (#966)

The ten groups and 427 triangles above are the **historical gain of
#1008** (`eb12915e`) on the listed donors. They are already in
`ef2947f8`. In particular, the host column describes the original
experiment. Four of those six cars now select different donors even
with `--legacy-host`.

Repeating the stock scan at `ef2947f8` (`out/roster.jsonl`) gave 759
player scenes. The default selected template 266 for 757 and donor
152 for both six-wheelers. Neither six-wheeler has a candidate.
At output LODs 1, 3, 4 and 5, `fh4_backing.collect` returned 31
role-37 candidates on 12 cars before assignment. Of these, 27 have
direct contacts on every piece (896 triangles after excluding the
paint-only pieces). The four others are the 188 triangles on the
E30, F355 and Elise GT1 from the seam-enclosed bridges of #1132.
The Elise's two extra-incidence groups still fail the source check.

`DamagePlan._geometry` passes the original assignment to
`fh4_backing.draw`. `Backing.owner` checks the full (slot, model)
pair for **every** contact, including paint already drawn. Only a
unanimous pair present in the drawn panel map with role 37 can
receive these missing triangles. `DamagePlan._finish` calls
`bound` afterwards. A shared transform slot or a shared role alone
does not establish a common owner.

With template 266, **zero** of the 31 groups qualify. There are
24 mixed groups (923 triangles) and seven unanimous chassis groups
(161 triangles, role 38). `hierarchy_gen.detect_layout` gives the
front structure a box enclosing the front panels but leaves it out
of `panel_tris`. `plan._build_host_free_field` represents role 37
by the box surface with `is_paint=False`. The generated body and
wing surfaces therefore offer different assignment evidence from a
donor's mesh. On the E30 at masks 4 and 8 the votes split 20 / 7 / 7
and 17 / 7 / 7 between chassis and wings. On the Silvia all 100
contacts are chassis. Neither case proves attachment to the front
structure. See `out/default/*.edges` and `out/before/*.edges` for
the pre-binding pairs, source triangle positions on the DSF grid
and original neighbours.

On `--legacy-host`, 20 groups (574 triangles) on eight cars have a
single role-37 owner. This includes the two F355 bridges (22
triangles). Count each group once per driving mask. The extra LOD3
pass in `fh4_forzavista.original_draw_count` uses a scratch builder.
See `out/owners.log` and `out/legacy/*.edges`.

| Car | Current donor | Groups | Triangles at masks 2 / 4 / 8 / 16 |
| --- | ---: | ---: | --- |
| BUG_EB110SS_92 | 211 | 1 | 92 / 0 / 0 / 0 |
| FER_355Berlinetta_94 | 213 | 4 | 62 / 10 / 11 / 11 |
| FUN_F9_18 | 150 | 2 | 0 / 12 / 11 / 0 |
| LOT_Esprit_02 | 225 | 3 | 22 / 7 / 6 / 0 |
| MAZ_RX7_85 | 171 | 4 | 0 / 12 / 12 / 0 |
| MG_MGA_58 | 129 | 3 | 71 / 24 / 16 / 0 |
| NIS_SilviaSpecR_00 | 229 | 1 | 119 / 0 / 0 / 0 |
| VAU_VX220_04 | 278 | 2 | 0 / 42 / 34 / 0 |

The RX-7 entries are two six-triangle pieces per coarse level.
Neither clean 96-triangle arch qualifies. The E30 now selects 179.
At mask 4 its 34 original votes split 26 / 4 / 4 between the front
structure and the two wings. At mask 8 they split 24 / 3 / 4.
Replaying donor 205 gives 34 and 31 votes on (0,12) respectively.
The historical E30 measurements therefore apply to that donor.

**Packed replay at `ef2947f8`.** With the six original donors
(`out/audit`, plus `out/legacy` for the Silvia and Bugatti), all ten
original groups occur once in part 0. Matching the 427 triangles
by ordered grid positions on their own model gives 395 boundary
edges and 443 internal joins. For each reversed edge both packed
positions and s12 endpoints agree, so linear interpolation also
agrees at half crush. The 1,281 directed edges are accounted for
by 395 + 2 × 443.

For the visual check, remove just those triangles from each packed
scene and render both versions at the same bounds (800 × 450, pitch
7°, distance 1.3 car lengths, yaw 0° and ±36.5°). At masks 4 / 8
the E30 lining fills 53 / 44 transparent pixels head-on and 6 / 5
at each quarter. The Silvia fills one at +36.5°. No view loses
coverage. These are measurements of the existing lining in the
current scene, separate from the earlier #1008 comparison.

The two default builds of the six cars and RX-7 in
`out/{before,after}` have identical vehicle chunks, including
kind 1 and UPVH. All 14 lint and package checks passed.
`out/rc/role37/diff.json` reports seven unchanged cars. See
`out/paired.log` for the checks and `out/audit.jpg` for the donor
diagnostic. No ownership rule changed.

**Runtime spot check.** E30 304, F355 305, MGA 307 and EB110 SS
309 loaded and drove in all three headless runs. The clean template
run was `vm1-20261226-190722`. Both the template run
`vm1-20261226-185910` and the original donors in
`vm1-20261226-190225` reported `fullVisualDamage ok` for each car.
All finished without a crash. The front, nose and cockpit views
check the cars in play. The edge counts above come from the packed
geometry.

## Platform backing (confirmed static, #966)

The stock `Platform` attachment also separates its inner returns from
paint. Apply the fender shader, flags, exterior pass and root checks
above to unmerged `body_a_LOD*` meshes on this attachment only. Of
759 player scenes, 476 have 2,037 candidate meshes before checking
the whole attachment and its contacts. The same diffuse constant
gives sRGB 0 on 2,017 and 15 on 20. Keep cockpit selection separate
even when both draw bits are present.

On the Integra the two 56-triangle rear arch returns each join 47
paint edges and one undercarriage edge. On the Bel Air the two
27-triangle returns each join 17 paint edges and six chrome edges.
Keep at least one paint contact and count every same-attachment
contact, including `dsf_trim_art` and `chrome`. Reject other materials
and ambiguous edges. Require all their original assignments to agree
on one UPVH chassis panel (part role 38) before slot collapse. The
Integra's coarser 15-triangle arch piece touches both the chassis and
a door. Leave it out. The separate fender rules are above.

Direct inclusion moved hinge 16 and changed 94 PDL bytes on the
Integra. Reusing late attachment preserves the existing packed faces,
including s9, s12 and AO, original assignments, hinges, collision,
UPVH and cockpit on the eight offline pairs in
`out/platform966/bound/{master,new}`. Extra part-0 triangles by mask
and rear gaps covered in the original 800 × 450 winding controls
are shown below. The RX-7, I-PACE, HSV GTS and DS23 chunks are
byte-identical.

| Car | 2 | 4 | 8 | 16 | Rear 2 | Rear 4 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ACU_IntegraR_01 | 316 | 83 | 71 | 6 | 125/130 | 95/588 |
| CHE_BelAir_57 | 92 | 13 | 13 | 7 | 15/30 | 34/38 |
| DOD_ViperGTSACR_99 | 821 | 229 | 225 | 106 | — | — |
| FOR_Hoonicorn_65 | 141 | 48 | 36 | 0 | — | — |

All recovered samples in these rear controls hit platform backing
first in a projection of the stock exterior body on the DSF grid.
Four front samples on the Bel Air at each level have a nearer
bumper draw. The clean Integra has four triangles coincident with
the separate rear bumper frame, with opposite winding in the source.
Let the bumper move independently. All 264 clean chassis edge matches
stay coincident under synthetic hinge rotation and full s12 crush.
See `nearest.log`, `duplicate.log` and `stress.log` in `out/platform966`.

The source sheets in `out/platform966/final/grid-*.png` cover 405
cars with contacts at the four standard levels. The older fleet
cross-check described above gives 10,938 pieces with chassis s9
on 392 cars, 1,459 on other pairs and 866 mixed. This estimates
scope only. For example, the older Hoonicorn predicts 135 triangles
across these levels and the current conversion adds 225.

### Closed trim returns (confirmed static, #966)

The same stock Platform mesh splits some returns at hard edges. In
the Integra clean mesh each 12-triangle piece meets three frame edges,
one undercarriage edge and six edges of the 13- and 56-triangle
paint-backed returns. On each side of the Bel Air an 11-triangle
piece meets ten chrome edges and a four-triangle piece meets one
undercarriage edge. Both also meet the 7- and 27-triangle painted
returns. Their independent trim contacts and all contacts of those
returns agree on the chassis.

Keep the index components separate. Each trim piece must have its
own reversed edge on original trim or chrome and another on a
directly paint-backed piece of the same mesh. Check pieces joined
along full edges together. Every trim boundary edge must occur once
each way at the exact decoded positions. Count all selected draws
at this level of the attachment, including other sections and meshes
omitted from the port. Also reject extra contacts on the painted
anchors, even along edges that look open in the port. Require one
original chassis assignment for the entire group and its anchors.
Keep the original winding, split normals and existing atlas cell.
The same test excludes the Integra's coarse trim next to the mixed
door and chassis return.

Across the 476 Platform candidates above, 1,132 trim components
pass the initial topology check at the four standard levels. None
has an exact boundary edge on another stock body attachment. The
raw count drops one triangle each on the i8 and i8 Roadster. Their
five-triangle LOD3 anchor has seven reverse contacts where the
accepted faces account for six. This leaves 1,130 components in
966 groups on 202 cars before damage assignment. The older fleet
s9 check estimates 892 chassis components (5,353 triangles on 179
cars), 219 mixed and 19 on other pairs. It predicts 56 triangles on
the Integra, where the actual pre-collapse assignments allow only
24. See `out/trim966/grid-*.png` for the initial source projections,
`veto.log` and `finalcounts.log` for the final selection.

Offline pairs against `12dec0e0` in `out/trim966/bound`. Counts are
additional part-0 triangles and newly covered background pixels in
fixed 800 × 450 views. The side camera looks along +X at zero pitch.

| Car | 2 | 4 | 8 | 16 | Direct coverage |
| --- | ---: | ---: | ---: | ---: | --- |
| ACU_IntegraR_01 | 24 | 0 | 0 | 0 | 2 clean rear, 66 clean side |
| CHE_BelAir_57 | 30 | 3 | 3 | 0 | 15 clean rear, 3 full rear at mask 4 |
| DOD_ViperGTSACR_99 | 0 | 12 | 12 | 8 | 48 side at mask 4 |
| MAZ_RX3_73 | 186 | 0 | 0 | 0 | 4 clean rear |
| NIS_GTR_17 | 34 | 0 | 0 | 0 | 100 clean side |

All listed pixels hit Platform backing first in the stock exterior
body projection on the DSF grid. The original clean rear gaps now
have 127/130 samples covered on the Integra and 30/30 on the Bel Air.
The Viper's 14 new mask-4 rear pixels have omitted bumper lining
in front. The side views hide far wheels and unlit far-side lamp
surfaces. Lamp IDs and all six switch responses stay unchanged there.
The GT-R's sRGB 15 cell decodes to 16 after packing. The other four
cars reuse black.

The 338 matching chassis edge pairs across these masks stay joined
under synthetic 25° hinge rotation and full s12 crush. The Integra
and GT-R have separate bumper edges coincident on the packed grid.
Those can move away. The Integra also has four opposite-wound
triangles against the bumper frame. Original vertices, assignments,
door tears, UPVH, PDL and cockpit bytes survive. The three host-187
lamp controls from #981, I-PACE and RX-7 have identical chunks.
Six views at four masks on the five changed cars and three lamp
controls retain the same visible lamp IDs and six switch responses
in all 192 comparisons (`lamps.log`).
See `boundaries.log`, `nearest.log`, `extra-extranearest.log`,
`swatches.log`, `damagecheck.log`, `stress.log` and
`extra-stress966.log` in `out/trim966`.

## Rear bumper lining (confirmed static, #966)

The stock Integra clean exterior has a 31-triangle return from the
rear wheel opening to the bumper skin. Four reversed boundary edges
meet `frame` and 29 meet paint in the same `BumperR` attachment.
The painted draw includes `bumperREmboss`. Both parts map to
`bumperRa`. The M3 has two 22-triangle returns, each with five
frame and 19 paint contacts. These pieces are absent from the
Platform model.

Take only unmerged `bumperR_a_LOD*` draws with the stock root,
pass 0x11, unsuffixed `backfacingGeo`, zero paint flags and the
simplediffuse CBMP colour above. Check each index component on
its own. Require both frame and paint and exactly one reverse
edge per boundary edge at the decoded positions. Count both
directions across all selected meshes at the level, including
omitted faces and other sections. Check the raw neighbour of each
edge against its actual ported subsection in this attachment.
This excludes free edges, multiple contacts, links through
another lining and other trim. The original winding, split normals
and existing atlas swatch survive. All qualifying colours are black.

DSF assigns `bumperR*` to UPVH role 36 (see `damage.md`).
Require one record with a body and hinge, its own transform slot,
model index and detachable MODL part. Every contact must already
belong to this drawn bumper before any slot collapse. Append after
assignment and box measurement and use the bumper's normal vertex
finish and merge paths. The chassis cannot take over the lining.
In 150 vanilla full entries all 126 grouped role-36 records have
positive model indices. None is secondary in its s9 pair. Check
secondary records too, since `host_panels` sets the group's role
from its first record and model zero is the chassis index.

Of 759 player cars, 435 have stock rear bumper backing draws and
349 have candidate meshes (1,775 across source levels). Checking
the four standard output levels leaves 41 pieces on 16 cars.
No exact boundary edge also met a separate stock body attachment
in the raw survey. All 41 survived damage assignment and packing.
The table gives the selected host, final s9 pair, added part-0
triangles by mask and change in aligned chunk size against
`e1fe41df`. The full entry also adds the same faces to the
bumper part. The VL has a second copy of the merged body.

| Car | Host | Slot/model | 2 | 4 | 8 | 16 | Bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| ACU_IntegraR_01 | 179 | 22/26 | 31 | 15 | 11 | 0 | 0 |
| HOL_CommodoreVK_85 | 187 | 24/27 | 0 | 0 | 0 | 4 | 0 |
| BMW_E46M3_05 | 227 | 21/23 | 44 | 18 | 10 | 0 | 4096 |
| FER_F142_10 | 176 | 21/24 | 0 | 11 | 16 | 0 | 0 |
| FOR_Supervan3_94 | 196 | 23/26 | 34 | 0 | 0 | 0 | 0 |
| HOL_CommodoreVL_88 | 213 | 22/25 | 0 | 0 | 4 | 0 | 0 |
| MAZ_MX5_13 | 203 | 26/30 | 46 | 0 | 0 | 0 | 0 |
| MER_SL65AMG_09 | 134 | 21/24 | 84 | 6 | 4 | 0 | 4096 |
| MER_SL65AMG_HE_09 | 134 | 21/24 | 84 | 6 | 4 | 0 | 0 |
| NIS_GTRLM_HE_95 | 228 | 21/26 | 200 | 0 | 0 | 0 | 4096 |
| NIS_R390_98 | 147 | 22/25 | 72 | 0 | 0 | 0 | 4096 |
| TOY_GT86_13 | 179 | 22/26 | 42 | 0 | 0 | 0 | 0 |
| jag_xes_15 | 206 | 24/31 | 2 | 0 | 0 | 0 | 0 |
| nis_gtrlm_95 | 228 | 21/26 | 200 | 0 | 0 | 0 | 8192 |
| por_928gts_93 | 176 | 23/26 | 12 | 0 | 0 | 0 | 0 |
| rad_rxc_15 | 196 | 23/26 | 28 | 4 | 0 | 0 | 0 |

In matched 800 × 450 side views the Integra has 686 nearer clean
samples, all hitting bumper lining first in the stock body projection
on the DSF grid. It gains five background pixels each at masks 4
and 8. The M3 gains 186, 179 and 181 at masks 2, 4 and 8.
At mask 2 the MX-5 gains 12, R390 three and GT86 55. The F142
gains 44 at mask 8 and the VK 13 in the low view at mask 16.
All these new samples hit bumper lining first. Some nearer samples
over existing geometry still have omitted Platform lining in front,
including 26 and 128 on the Integra at masks 4 and 8 and 502 on
the F142 at mask 8.

All 1,002 bumper edge matches stayed closed at rest, at the packed
hinge limit (0.125664 rad at +0x20), at full s12 crush, at crush
with the opposite rotation and with 0.5 m rearward separation.
These are synthetic poses. The 114 coincident reverse edges on
other parts after packing can separate. On the Supervan 31 lining
triangles oppose Platform paint on the grid. Their largest corner
offsets before rounding are 0.011 to 0.034 mm. Each SL65 has two
clean triangles whose 0.045 mm edge collapses on the 1/4096 m grid.
No new triangle duplicates an original one with the same winding.

Original triangle records including AO, assignments, door tear
measurements, shut lines, UPVH, PDL and cockpit bytes survived.
Seven 640 × 280 views at each of 26 changed car/mask pairs kept
visible lamp IDs and all six switch responses in 182 comparisons.
Both Vipers and I-PACE have unchanged chunks.

The 1999 Viper's 259-triangle clean group includes two pieces
with no direct contact. Mask 4 also has repeated edges. On the
Formula Drift #43 Viper, a broader trial accepted paint and
`painted_metal_RGH` without frame. At mask 16, yaw 180° and
pitch 7°, it hid 13 samples of left brake/running lamp 2. The
bumper was 6.22 to 12.32 mm closer in the packed view. Both
the raw and grid projections hit `bumperR_a_LOD5/backfacingGeo`
first and `taillightL_a_LOD5/lights_smooth_CH1` at all 13 samples
when the lining was omitted. This is source occlusion. The trial
did not change lamp data. Paint-only and non-frame returns remain
open along with mixed groups and the Bel Air's trim returns.

See `out/bumper966` for `survey.jsonl`, `selected.jsonl`,
`targets.log`, `occlusion.log`, `nearest-*.log` and the comparison
sheets. Final pairs are in `verified/bound/{master,new}`.
See `verified/summary.log`, `motion-*.log`, `tiny.log`,
`closestall.log`, `lightfinal.log` and `backfill.log`.

### One-sided bumper returns (confirmed static, #966)

Rebuilding all 16 changed cars and three controls on `4c3755d2`
reproduced all 38 previous chunks byte for byte. Rechecking the
decoded positions of the added pieces at all 26 car/mask pairs
found seven with a return on just one side, 15 with pieces on both
sides and four crossing the centreline. FH4 +X maps to DSF −X,
the camera at yaw +90°. The opposite camera is at −90°.

The counts below are pixels in level 800 × 450 views. Restored
means a nearer surface where the first stock body hit on the DSF
grid is bumper lining. Missing counts stock bumper hits still in
front of the revised pack on the opposite side. They can cover
other geometry as well as background.

| Car | Mask | Restored FH4 side | Restored | Missing opposite | Opposite source |
| --- | ---: | --- | ---: | ---: | --- |
| Integra | 2 | +X | 686 | 679 | 31 triangles, one free edge |
| F142 | 4 | −X | 996 | 996 | 11 + 1 split triangles |
| Commodore VL | 8 | −X | 195 | 195 | 5 + 1 split triangles |
| SL65 | 4 | −X | 492 | 492 | 6 + 1 split triangles |
| SL65 | 8 | −X | 431 | 455 | 4 + 1 split triangles |
| SL65 HE | 4 | −X | 436 | 436 | 6 + 1 split triangles |
| SL65 HE | 8 | −X | 375 | 399 | 4 + 1 split triangles |

The Integra's −X return has 28 paint contacts and four frame
contacts. Its last edge has no opposite. At masks 4 and 8 both
sides qualify. In the six other cases the excluded pieces each
share one boundary edge with a separate lining triangle. Neither
piece closes directly against the original skin. Keep the authored
splits. The SL65 and HE also miss 13 samples each on the restored
side at mask 8. The few nearer pixels on their unrestored sides
(3/18 and 0/20 at masks 4/8) have Platform lining ahead of them.

Both side cameras at zero pitch and at 7° (640 × 280) kept all
six lamp switch responses in 104 comparisons. At zero pitch the
R390 mask 2 lost one transparent far-side lamp sample per view
(IDs 2 and 5). Raw and grid projections hit bumper lining first
on both rays. Removing it exposes `SecondaryLights/glassLRFL`
and `glassRRFL` respectively. The other 102 comparisons kept
all visible IDs. See `out/bumper966/revision` for `rawsides.log`,
`sides.jpg`, `sides-*.log`, `depth-*.log`, `overlay.log`,
`impact-0.log` and `suite.log`.

### Rear returns across a single split (confirmed static, #966)

The six split sides above have exactly one unpaired edge per
index component when tested against the original bumper skin.
In the same lining draw the second component has the exact
decoded endpoints in reverse order. On the F142 at mask 4, the
11-triangle piece has eight paint and four frame contacts, the
one-triangle piece one of each. Together they have 14 external
and 11 internal edges. The seam need not be smooth. Face normals
across the split differ by 0.15° on the clean F142 and 114.69°
on the Focus at mask 4.

Keep the position of each missing contact in the boundary list.
Pair only two components with one such edge each, in one mesh
and level. Each needs its own frame and paint contacts. Check
every triangle edge, including the seam and edges inside either
piece, for exactly one incidence in each direction across all
selected draws in the attachment. Check every external edge
against its original subsection and decoded neighbour as before.
Submit both index lists as one return with all external contacts
voting together for the independent bumper. Keep both copies of
each split vertex, their normals and the original winding.

Of 12,724 components in the 349-car source survey, 225 on 59 cars
have direct frame and paint contacts and one remaining edge to
another lining component. Only 32 form reciprocal pairs under
these rules. All 16 pairs passed the full edge census, including
a separate check for exact contacts in other stock body attachments.
All 41 previously admitted returns still qualify. The number of
cars with rear lining rises from 16 to 18 of 759.

Paired stock builds against `730f32fa`. Counts are added part-0
triangles by mask and aligned chunk growth. No mask 16 changed.

| Car | Final slot/model | 2 | 4 | 8 | Bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| FER_F142_10 | 21/24 | 76 | 12 | 0 | 4096 |
| HOL_CommodoreVL_88 | 22/25 | 0 | 0 | 6 | 0 |
| MER_SL65AMG_09 | 21/24 | 0 | 7 | 5 | 4096 |
| MER_SL65AMG_HE_09 | 21/24 | 0 | 7 | 5 | 0 |
| FOR_FocusRS_17 | 23/26 | 0 | 28 | 16 | 4096 |
| FOR_FocusRS_RETAIL_17 | 23/26 | 0 | 28 | 16 | 4096 |

The six FH4 +X returns now cover 996 F142, 195 VL, 492/442
SL65 and 436/386 SL65 HE side samples in the level views above.
The remaining 13 per side on each SL65 at mask 8 are in the
separate `BumperR/trunkBay_a_LOD4/backfacingGeo` draw.
The clean F142 covers 992/998 samples from +90°/−90° including
18/19 newly covered background pixels. At mask 4 it gains 31
background pixels at +90°. At −90° 122 nearer F142 and three
nearer SL65 samples have omitted Platform lining ahead.

The two Focus models gain one visible sample per side at mask 4
and none at mask 8. On each side at mask 8, four of the five
triangles in one index component meet the fifth only at a vertex.
Those four are already closed against three paint and three frame
edges. The fifth has one paint and one frame contact of its own
and shares an edge with the other three-triangle component.

All 242 external and 188 internal edges stayed joined in the same
five synthetic poses used above. Each full-entry bumper part has
the same added records as the merged body. The 20 extra reverse
edges on the packed Platform grid can separate. There are no new
collapsed or duplicate faces. Original triangle records, panel
assignments, shut lines, UPVH, PDL and cockpit bytes survived.
Both level views and eight views at 7° pitch kept visible lamp
IDs and all six switch responses in 110 comparisons.

Integra, R390, M3, both Vipers and I-PACE have identical chunks.
The Integra clean −X piece has no matching edge and still accounts
for 679 missing samples. Separate five-component chains at masks
4 and 8 and the R390's two pairs sharing 15 edges each remain
outside the single-edge rule.

See `out/split966` for `scope2.log`, `census.log`, `auditraw.log`,
`delta.log`, `topology.log`, `focus.log`, `bound/{master,new,rc}`,
`truehits.log`, `sl.log`, `leftovers.log`, `seamcheck.log`,
`proofalias-0.log`, `paired-*.log`, `source.jpg`, `returns.jpg`
and `motion.jpg`.

### Complete groups in one bumper draw (confirmed static, #966)

The number of splits is an attribute of the source mesh. In the
R390's `bumperR_a_LODS0`, each of two U-shaped grooves has a pair
of 57-triangle linings. Each member meets 42 paint and two frame
edges. The other 15 edges coincide in reverse order with the
second member. The Integra's `bumperR_a_LOD3` and `bumperR_a_LOD4`
each have a chain of five components with four such seams.

Within one draw and level, connect components by whole edges
missing from the original skin contacts. Count every occurrence
before accepting a group. Each seam must occur once in each
direction, even when a third component repeats an earlier edge.
Retain the check across all source draws for every triangle edge
and the single panel vote across all original contacts.

Require direct paint and frame contacts on each island connected
by whole decoded edges within an index component. A point contact
cannot supply either material. Of the 87 admitted components, 83
have one island each. The other four are the Focus RS and Retail
mask 8 pieces described above. Both islands in each have both
materials. Using index pairs for this check would split a previous
seven-triangle Integra mask 4 return into two and five triangles.
Its edge (305, 304) is exactly reversed by (312, 305) because
indices 304 and 312 have identical decoded positions. Preserve both.

In the same 759-car survey, 575 components on 106 cars have both
contacts, lining neighbours and no other unresolved boundary.
Only 46 form complete groups, including all 16 previous pairs.
All 41 previously closed single components remain. The four
additional groups increase rear lining from 1,198 to 1,455
triangles on the same 18 cars. No other stock attachment has
an exact incidence on any new edge.

Paired builds against `4faf5cd4`. Counts are part-0 additions.
Internal edges include the seams. The last column counts nearer
pixels at yaw −143.5° and +143.5° where the new triangle is first
in the stock body projection rounded to DSF's 1/4096 m grid.

| Car | Mask | Slot/model | Faces | External | Internal | Seams | Nearer pixels |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| NIS_R390_98 | 2 | 22/25 | 228 | 176 | 254 | 30 | 582 / 577 |
| ACU_IntegraR_01 | 4 | 22/26 | 15 | 17 | 14 | 4 | 13,858 / 12,728 |
| ACU_IntegraR_01 | 8 | 22/26 | 14 | 16 | 13 | 4 | 13,970 / 12,680 |

At 50° pitch (1200 × 1000), the R390 fills 62 and 65 previously
transparent pixels along the grooves. From below at −25° pitch
(1200 × 680), the Integra fills zero and eight at each level.
Before rounding, six R390 and 23 Integra depth samples instead
hit original paint or undercarriage. The level side views have
no change. The clean Integra −X opening still lacks 679 samples.
At 7° pitch the eight views gain 63 nearer R390 samples and ten
on the Integra at mask 4. The R390 still lacks six rear and two
and three rear-quarter samples on two 30-triangle returns that
touch paint alone. All 36 comparisons preserve visible lamp IDs
and the six switch responses.

All 209 external and 281 internal edges stayed joined at rest,
at hinge limit, at full crush, with both transforms and with a
0.5 m rear displacement. The detached Integra bumper has the
same added records as part 0. At each changed Integra level one
Platform undercarriage edge coincides only after packing and
can separate. No new collapsed, duplicate or reversed faces.
Original triangle records, panel assignments, UPVH, PDL and
cockpit bytes survived. Draw counts stay fixed. The R390 chunk
grows by 8,192 bytes and the Integra chunk stays the same size.
The F142, both Focus models, M3, both Vipers and I-PACE have
identical chunks. The five standard render comparisons report
no changed regions on either affected car.

See `out/joins966` for `scope2.log`, `auditgroups.log`, `islands.log`,
`islanddetail.log`, `delta.log`, `bound/{latest-base,latest-new,rc}`,
`rebased.log`, `proofalias-0.log`, `seamcheck-0.log`, `paired-0.log`,
`truehits-0.log`, `angles.log`, `identify.log`, `lower.log`, `top.log`,
`underside.log`, `above.log`, `shell.jpg`, `R390.jpg` and `Integra.jpg`.

## Front bumper returns (confirmed static, #966)

The Integra's front wheel openings show the background and, from
behind, the inside of the front indicators. In the stock
`bumperF_a_LODS0/backfacingGeo` draw, two 26-triangle arch returns
meet an 84-triangle lower strip and two single-triangle end caps.
The five pieces meet at four whole edges with reversed winding.
The perimeter meets 124 paint, 14 frame and two rubber edges.
Each cap reaches frame and rubber. At masks 4 and 8 the lower end
of the five-piece chain reaches paint alone. The 35 triangles
meet 28 paint and nine frame edges at each level.

Use the stock root, pass 0x11, flags, `simplediffuse` colour and
unmerged mesh checks above with `bumperF_a_LOD*`. Check every
directed triangle edge across the selected draws of this attachment.
Require exactly one occurrence in each direction. A split can close
only against another piece of the same lining draw and level.
For each island connected by whole decoded edges within a piece,
require at least one direct reversed edge against the bumper's
own frame or paint. Then require both on every island of the
complete group. A shared point cannot transfer either contact.
Front `bumperf/rubbertrim` can close a boundary and must vote for
the same panel, but supplies neither anchor. The rear rule still
requires both per island within each piece.

`BumperF` maps to `bumperFa`. In 150 vanilla full entries, 139 have
a primary UPVH role 35 and none has it as a secondary record.
Three (127, 161, 248) lack a hinge. Without role 35 the section
falls back to 37 on eight hosts and 38 on three. Add lining only
on a unique drawn role 35 with its own slot, model, body, hinge
and detached part. Require every original boundary triangle in
this attachment to have that assignment before slot collapse.
Append after the original panel and box calculations.

Of 759 player cars, 429 have front bumper backing draws. On 381
cars the draw checks select 1,933 draws and 16,502 index components.
All 45 accepted groups also pass the incidence check across other
stock body attachments. The table counts added part-0 triangles.
Mask 16 stays unchanged. The last column is the total surviving
if every piece needs both materials on every island. That admits
22 groups and 381 triangles on eight cars. It loses both 122-face
FF wheel returns, the coarser C63 and all three Integra returns.
The complete groups add 1,805 triangles on 19 cars.

| FH4 media | Host | Slot/model | Mask 2 | Mask 4 | Mask 8 | Both per island |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ACU_IntegraR_01 | 179 | 15/18 | 138 | 35 | 35 | 0 |
| ALF_Giulia_16 | 196 | 16/18 | 8 | 0 | 0 | 0 |
| ALF_Giulia_HE_16 | 196 | 16/18 | 8 | 0 | 0 | 0 |
| BMW_E46M3_05 | 227 | 16/18 | 38 | 14 | 12 | 64 |
| CHE_ImpalaSS_96 | 165 | 16/18 | 96 | 27 | 21 | 0 |
| FER_355Berlinetta_94 | 176 | 14/16 | 74 | 0 | 0 | 74 |
| FER_599XX_10 | 134 | 15/18 | 0 | 66 | 54 | 0 |
| FER_F142_10 | 176 | 14/16 | 0 | 25 | 8 | 33 |
| FER_F151_11 | 134 | 15/18 | 284 | 0 | 0 | 40 |
| MAZ_MX5_13 | 203 | 19/21 | 0 | 20 | 0 | 20 |
| MAZ_RX7_85 | 208 | 15/18 | 100 | 0 | 0 | 0 |
| MER_AMGGTR_17 | 147 | 16/18 | 166 | 0 | 0 | 0 |
| MER_AMGGTR_RETAIL_17 | 147 | 16/18 | 166 | 0 | 0 | 0 |
| MER_C63AMG_12 | 176 | 14/16 | 64 | 26 | 0 | 64 |
| por_928gts_93 | 176 | 14/16 | 0 | 42 | 0 | 0 |
| TOY_GT86_13 | 179 | 15/18 | 124 | 14 | 0 | 0 |
| TOY_SupraRZ_98 | 229 | 16/18 | 2 | 0 | 0 | 2 |
| VAU_CorsaVXR_09 | 274 | 16/18 | 0 | 0 | 54 | 0 |
| VW_SciroccoR_11 | 274 | 16/18 | 52 | 18 | 14 | 84 |

### Visibility and motion

At 800 × 450 and level yaw +90° and −90°, count previously
transparent pixels where the added face also comes first in the
stock body projection on DSF's grid. The Integra gains 140/134,
153/154 and 153/154 at masks 2, 4 and 8. The Scirocco gains
292/292, 288/288 and 282/282. The C63 gains 291/296 and 454/452.
Some new surfaces still lack stock fender lining in front.
On the 1985 RX-7 that covers all 70 filled pixels per side.
On the F142 at mask 8, fender lining precedes all 611 nearer
+X pixels. The −X view fills 183 pixels with the stock first hit.

For each of 31 changed car and mask pairs, compare those two views,
level front and eight directions at 7° pitch (640 × 280) with six
lamp switches. In 26 of 341 comparisons, lining hides 320 visible
lamp pixels across the Integra, F142, FF, Scirocco and C63. None
appear. All 320 hit the added lining first on the grid. Before
rounding, 318 hit it and two Scirocco mask 4 rear-quarter rays
hit opaque bumper frame. From yaw −143.5° and +143.5° the clean
Integra loses 20 and 19 indicator pixels. Stock lining is at least
317.8 mm ahead. Front responses stay at 372 and 375 pixels, each
visible side at 79.

The 1,613 external and 1,901 internal edges stay joined at rest,
at the hinge limit, at full s12 crush, at the opposite limit
with crush and at 0.5 m separation. Where the full entry includes
the added triangles the detached part has identical records.
Another 152 edges coincide with other panels after packing and can
separate. Both AMG GT R variants have four faces opposite packed
fender frame faces. Their source vertices differ by 0.0094 to
0.0207 mm. No new collapsed or same-winding duplicate faces.

For the Integra, repeat the front, sides and rear quarters at
400 × 226 with each moving pose and the isolated full-entry part
13 (70 comparisons). Front indicator responses survive every pose.
The isolated bumper retains all 34 triangles per indicator at each
full-entry level. Front switches affect 105/98 pixels on mask 4
and 100/97 on mask 8. With crush and negative hinge travel at
+90° yaw, 14 and 28 far-side ID 5 pixels disappear. Reprojecting
the source triangles at their packed damage endpoints puts the
18-triangle lower strip at least 380.88 and 381.18 mm ahead.
Both near-side ID 6 pixels remain at each level.

The standard comparison flags side trim on the M3, FF, C63 and
Scirocco. In the FF front view the 101 cabin and 36 wheel pixels
lost along the bonnet seam all hit added lining in the new pack.
The stock body on DSF's grid puts that lining first on 101 cabin
and 31 wheel rays. Five wheel rays first hit omitted
`PrimaryLights/headlightL_a_LODS0/backfacinggeo`. Without rounding,
one cabin ray first hits bonnet paint. All 56,425 cabin and 45,828
wheel triangle positions agree. From the reported driver's eye
(0.4002, 0.7441, −0.4898), day and dark images match pixel for
pixel at 1280 × 720.

Seven cars lack the legacy reference cache (both Giulias, both AMG
GT Rs, GT86, MX-5 and 928). Paired packed renders in the five
standard views found no reportable material changes on them.
The original triangle records, panel assignments, UPVH, PDL, lamp
IDs and cockpit bytes survive. The 19 chunks grow by 57,344 bytes
in total, with 17 more full-entry submodels and no additional
clean-entry submodels. The 1957 Bel Air, R390 and 1997 RX-7 chunks
are identical. The Bel Air's 172-face chrome return has
two free edges and no transparent loss in the sampled views.
The Integra still loses 198 pixels per side on the two open
mask 16 returns.

See `out/front966` for `scope.log`, `census.log`, `eligible*.jsonl`,
`auditfront.log`, `hosts.log`, `bound/{master,new,rc}`, `finalcheck-*`,
`proofalias-*`, `overlap-*`, `near.log`, `seamcheck-*`, `paired-*`,
`rays-*`, `backfill-*`, `ffsource.log`, `loss.log`, `leaks.log`,
`switch.log`, `poseproof.log`, `cost.log`, `arch.jpg`, `others.jpg`,
`motion.jpg`, `rearproof.jpg`, `ff.jpg`, `other.jpg` and `remaining.jpg`.
The paired rebuilds against `4f39d7e0` are in
`bound/{latest-base,latest-new}` and `rebased-*.log`.

### Unified front and rear bumper returns with opaque bumper trim (confirmed static + runtime, #966)

Two asymmetries remained in `_closed_returns` and `_return_source` after
#1000 and #1003:

- Rear bumper returns (`BumperR`) still required every split component
  individually to touch both `paint` and `frame` (`both_per_piece=True`),
  while front bumpers (`BumperF`) and front-structure fenders already
  required direct anchor contacts on every piece's edge-connected islands
  and both anchors (`paint` + `frame`) on every island of the joined
  closed group.
- Non-anchor bumper trim contacts were special-cased to
  `part == "bumperf"` and `name == "rubbertrim"`. In stock FH4 bumper
  meshes, closed `paint + frame` returns also close against other opaque
  (`render_pass == 0x11`) same-attachment `dsf_trim_art` draws on both
  front and rear bumpers — notably `undercarriage` / `undercarriage_001`
  (e.g. `AST_Vanquish_13`, `FER_LaFerrari_13`, `BUG_EB110SS_92`),
  `metalPainted_001` (`FER_F142_10` clean front wheel arches),
  `blkplastic_*` and `carbonfiber_*`.

Unifying `_closed_returns` so `BumperR` uses the same group-level
closure as `BumperF`, and generalizing `_return_source` on
`BUMPER_ROLES` so any opaque (`render_pass == 0x11`) same-attachment
(`part == attachment`) bumper draw with `role == "dsf_trim_art"` closes
a boundary edge and votes on the unique independent role-35/36 bumper
owner (anchor `None`, never substituting for `paint` or `frame`), keeps
alpha-cutout `0x38` badges/screws, other parts (`trunkBay`, etc.) and
`chrome` excluded.

Across all 759 stock FH4 player scenes at standard output levels
(LOD1/3/4/5 -> masks 2/4/8/16):

- Source-level census: **76 newly affected cars**, **+249 closed
  groups**, **+11,223 triangles** (`BumperF`: +45 cars, +132 groups,
  +5,249 triangles; `BumperR`: +44 cars, +117 groups, +5,974 triangles,
  of which +20 cars / +2,482 triangles come from `BumperR` split-group
  parity alone).
- Host `bumper_panel` filter: **74 host-eligible cars** (+244 groups,
  +11,031 triangles: 44 `BumperF` cars / +5,207 triangles and 43
  `BumperR` cars / +5,824 triangles, including 19 `BumperR` split-only
  cars / +2,332 triangles). Two cars are properly rejected because their
  selected hosts lack an independent role-35/36 bumper panel
  (`MER_190E_90` host 205 `BumperF`; `REN_ClioWilliams_93` host 126
  `BumperR`).
- Safety audit across all 74 host-eligible cars: **0** non-opaque
  (`render_pass != 0x11`) `dsf_trim_art` contacts and **0** exact
  cross-attachment edge incidences against other stock exterior
  attachments.

Matched paired builds against `6a38a133` in
`out/verify966-rebased/{before,after}` (4 affected cars + 3 unchanged
controls):

| FH4 car | Host | Clean 2 | Full 4 | Full 8 | Full 16 | Detached part | Owner / internal edges | Chunk delta |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| FER_F142_10 | 176 | +72 | 0 | 0 | 0 | 0 | 76 / 70 | +0 B |
| NIS_FairladyZ_03 | 227 | +382 | +202 | +38 | 0 | +114 (p10), +126 (p2) | 422 / 722 | +24,576 B |
| AST_Vanquish_13 | 134 | +276 | +88 | +72 | +52 | +212 (p2) | 358 / 553 | +16,384 B |
| TOY_GT86_13 | 179 | +182 | +36 | +36 | 0 | +72 (p2) | 256 / 253 | +12,288 B |

- All three controls (`CHE_BelAir_57`, `MER_AMGGTR_17`, `ACU_IntegraR_01`)
  are **byte-identical** (`render_compare diff`: 4 changed, 3 unchanged).
- All four affected cars preserve byte-identical UPVH (including PDL,
  hinges, bodies and light tables), byte-identical interior entries,
  all original packed triangle vertex bytes, and exact part-0 /
  detached-bumper triangle parity. All 1,112 owner edges and 1,598
  internal joins share identical packed `s9` pairs with **0.0000 mm**
  maximum `s12` crush error.
- Offline 800 × 450 physical renders across 11 views (`front3q`,
  `rear3q`, `left`, `right`, `left_low`, `right_low`, `front_obL/R`,
  `rear_obL/R`, `rear_low`) at clean mask 2 and full masks 4/8:
  - `FER_F142_10` clean mask 2 fills **+326 / +328** transparent
    background pixels and **+779 / +784** nearer pixels on left / right
    front wheel openings (0 lit lamp diffs in side views; 2 pixels on
    each rear oblique where added lining blocks rear-shining front lamp
    backs through the open arch).
  - `AST_Vanquish_13` fills **+343** (clean 2), **+360** (full 4) and
    **+366** (full 8) transparent background pixels beneath the rear
    taillights and boot shut line in `rear3q` (0 lamp ID diffs).
  - `TOY_GT86_13` fills **+106 / +105** (full 4) and **+123 / +123**
    (full 8) transparent background pixels and **+783 / +799** nearer
    pixels in the rear wheel openings (0 lamp ID diffs across all views).
  - `NIS_FairladyZ_03` adds **+522** nearer clean rear lower bumper
    pixels and fills **+25** (`full4:rear3q`) and **+62 / +63**
    (`full8:left_low/right_low`) transparent pixels (0 lit lamp diffs).
- Paired headless VM verification (`vm2-20261225-161821` before vs
  `vm2-20261225-162058` after, `ProbeIds 304,306,305`, `Views left,right`):
  both runs finished with `crashed=False`, and `AST_Vanquish_13`
  `observe-08.png` confirms the lower taillight-housing road see-through
  and boot shut-line gap are closed in game.

Remaining open cases under #966 after #1041: `ACU_IntegraR_01` clean
`-X` rear bumper return (one open boundary edge spanning a two-edge
`carpaint` path with 1.63 mm deviation) and open mask-16 front bumper
returns (no `frame` contacts at LOD5, eight open inner edges);
`CHE_BelAir_57` chrome-only front and `metalPainted_001` rear bumper
returns (no `carpaint` + `frame`); `MAZ_RX7_85` mixed wing/chassis
fender arch components; `FER_F142_10` open/mixed mask-8 fender returns;
and closed paint-only, chrome-only or trim-only bumper returns.

### Watertight seam-enclosed bridges, multi-hop Platform chains, and 2-hop T-junctions (confirmed static, #966)

Three purely topological closures remained in `fh4_backing.py` after
#1041:

1. **R1a — `Platform` seam-enclosed bridges and multi-hop chains
   (`_closed_trim`, `_platform_trim`):** Previously `_contacts` dropped
   0-contact seam-only components on `Platform` and `_closed_trim`
   required every trim component individually to touch a `painted`
   piece directly. On `CHE_BelAir_57` clean `Platform` (`body_a_LODS0`),
   `P15(24t)` has 0 external skin contacts (all 14 boundary edges close
   against `P02/P05/P07/P13/P14`), and `P02(6t)` / `P07(4t)` reach
   `painted` anchor `P14(22t)` in two hops through `P05/P13/P15`
   (50 triangles total). Keeping aligned per-edge contact lists from
   `_contacts` across all attachments, building connected components
   over all valid non-painted components along whole seam edges,
   requiring exact reciprocal seam closure with at least one `painted`
   anchor, verifying `counts[a,b] == counts[b,a] == 1` across every
   internal and boundary edge of the group (and no extra source faces
   on any anchor boundary edge), and requiring unanimous chassis
   (`role 38`) ownership recovers both 0-contact bridges and multi-hop
   chains without admitting any open or non-manifold piece.
2. **R1b — `_closed_returns` seam-enclosed 0-external-edge bridges
   (`Fenders`, `BumperF`, `BumperR`):** Previously `_return_groups`
   dropped components with `0` external skin contacts (`not materials`)
   and `_closed_returns` vetoed them via per-piece
   `_anchored_islands(edges[i], anchors)`. On `BMW_M3E30_91` clean
   `Fenders` (`fenders_a_LODS0`), `P08(14t)` has 0 external boundary
   edges and bridges `P03(18t)`, `P04(70t)`, `P06(11t)` and `P07(11t)`
   along 16 exact reversed edges (54 missing front-structure triangles).
   Allowing `0`-external-edge pieces in `_return_groups` (`materials <=
   RETURN_MATERIALS`) and skipping the per-piece `_anchored_islands`
   check *only* for components with `0` external boundary edges — while
   still requiring every component *with* external boundary edges to
   anchor every edge-connected island directly, requiring the joined
   group to have every required anchor material (`paint` + `frame`,
   plus `undercarriage` on `Fenders`), and requiring unanimous
   single-panel ownership — recovers seam-enclosed bridges while
   continuing to reject unanchored trim pieces and paint-only groups
   (e.g. `DOD_ViperGTSACR_99` `BumperR`).
3. **R2 — Exact 2-hop unpaired-edge T-junction bridge in
   `_closed_returns` (`_t_junction_bridges`):** On `ACU_IntegraR_01`
   clean `BumperR` (`bumperR_a_LODS0`), both `P06(31t)` (the missing
   `-X` rear wheel arch return) and `P03(36t)` (part of the 5-piece
   83-triangle lower valance group `{P00..P04}`) have one unpaired
   backing edge `(a, b)` spanned by a unique 2-hop path
   `(b -> mid -> a)` of unpaired `bumperREmboss/carpaint` edges where
   `unpaired_deg(mid) == (1, 1)`. Resolving any unpaired backing edge
   (`counts[a,b] == 1 and counts[b,a] == 0`) across the attachment's
   unpaired edge graph (`counts[u,v] == 1 and counts[v,u] == 0`) with
   a unique 2-hop path `(b -> mid -> a)` of allowed ported skin edges
   in `RETURN_MATERIALS` matching `_return_source` and
   `unpaired_deg(mid) == (1, 1)` includes *both* skin triangles in the
   unanimous panel vote. The original authored backing triangle is kept
   unmodified: subdividing `P06(31t)` at `mid` (`t = -0.0018`,
   1.633 mm corner offset) would invert winding (`dot = -0.2465`) on
   `(a, mid, c)`, whereas Forza itself draws the unmodified 31-triangle
   backing directly.
4. **R3 audit — `Fenders` `"body_fh4" in materials` (rejected):**
   Audited across all 759 stock player scenes at LOD1/3/4/5. Relaxing
   `Fenders` direct paint backing from `materials == {"body_fh4"}` to
   `"body_fh4" in materials` would admit **1,816 pieces on 249 cars
   (+30,935 triangles)**, of which **1,754 (96.6%) are open** (up to
   112 free edges, including large undercarriage/frame/radiator/grille
   inner tubs such as `POR_911Singer_90` 231t / 77 open edges,
   `KIA_Stinger_18` 178t / 94 open edges, and `FOR_FocusRSRX_16` 158t /
   112 open edges). Left excluded from `collect()` pending stricter
   closure evidence.

Across all 759 stock FH4 player scenes at standard output levels
(LOD1/3/4/5 -> masks 2/4/8/16):

- **R1a (`Platform` bridges & multi-hop chains):** **191 cars**, 371
  car/LOD entries, **+12,950 source triangles** (0 regressions).
- **R1b (`_closed_returns` 0-external-edge bridges):** **42 cars**, 83
  car/LOD entries, **+8,073 source triangles** (`Fenders`: 3 cars /
  +188t — `BMW_M3E30_91`, `FER_355Berlinetta_94`, `LOT_EliseGT1_97`;
  `BumperF`: 25 cars / +4,253t; `BumperR`: 17 cars / +3,632t;
  0 regressions). Host `bumper_panel` filter: **41 host-eligible cars**
  (+7,836t); 1 car properly rejected because host 126 lacks an
  independent role-36 rear bumper (`NIS_240SX_94`, 237t).
- **R2 (`_closed_returns` 2-hop T-junction bridges):** **13 cars**, 15
  car/LOD entries, **+2,178 source triangles** (`BumperF`: 4 cars /
  +1,036t; `BumperR`: 9 cars / +1,142t; all **13/13** host-eligible,
  including exact 0.000 mm collinear T-junctions on `jag_xes_15`
  `BumperR` LOD3 and `ACU_IntegraR_01` `BumperR` LOD1 `P06(31)` +
  `P03(36)`).
- **Union (R1a | R1b | R2):** **223 cars**, **+23,201 source
  triangles** before damage-panel ownership filtering.
- **Cross-attachment safety audit** across all 49 unique R1b/R2 cars:
  **0** exact cross-attachment edge incidences against other stock
  exterior attachments.

Matched paired builds against `a3df9bc0` in `out/verify966/{before,after}`
(5 affected cars + 1 unchanged control `MAZ_RX7_85`):

| FH4 car | Host | Lint | Clean 2 | Full 4 | Full 8 | Full 16 | Detached part | Chunk delta |
| --- | ---: | --- | ---: | ---: | ---: | ---: | --- | ---: |
| `ACU_IntegraR_01` | 179 | 0 problem(s) | +114 | +1 | +1 | 0 | p1@m4:+1, p1@m8:+1 | +4,096 B |
| `CHE_BelAir_57` | 153 | 0 problem(s) | +50 | 0 | 0 | +23 | p1@m16:+23 | +4,096 B |
| `BMW_M3E30_91` | 205 | 0 problem(s) | +184 | +43 | +38 | 0 | p1/p2@m4:+43, @m8:+38 | +12,288 B |
| `FER_F142_10` | 176 | 0 problem(s) | 0 | 0 | 0 | +1 | p1@m16:+1 | +0 B |
| `DOD_ViperGTSACR_99` | 182 | 0 problem(s) | +101 | +6 | +6 | +6 | p1@m4/m8/m16:+6 | +4,096 B |
| `MAZ_RX7_85` (control) | 208 | 0 problem(s) | 0 | 0 | 0 | 0 | — | +0 B (byte-identical) |

- Visual digest check (`render_compare diff` in
  `out/rc/fh4-backing-topo-966`): **5 changed**, **1 unchanged**
  (`MAZ_RX7_85` byte-identical).
- All 5 changed cars preserve **100% of original packed triangle vertex
  bytes** across clean mask 2 and full masks 4/8/16, **byte-identical
  UPVH** (PDL, hinges, bodies, light tables), and **byte-identical
  interior (`kind 1`)** entries.
- Offline 800 × 450 physical renders across the 5 standard views
  (`front3q`, `rear3q`, `side`, `front`, `rear`) plus low/oblique
  checks (`right`, `left`, `right_low`, `left_low`, `front_low`,
  `rear_low`, `rear3q_low`, `rear3q_neg_low`):
  - **0 lit lamp diffs** and **0 lost background pixels** across every
    view of every car.
  - `ACU_IntegraR_01` clean mask 2 closes the `-X` rear wheel arch gap
    (`P06(31)`, `183` RGB diff px / `+12` filled bg at `right`, `543`
    RGB diff px at `right_low`) and lower rear valance / exhaust cutout
    (`{P00..P04}` via `P03(36)`, `339` RGB diff px at `rear_low`, `354`
    RGB diff px / `+4` filled bg at `rear3q_low`).
  - `DOD_ViperGTSACR_99` recovers its watertight `Platform` chassis
    caps (`+101` clean m2) while its paint-only `BumperR` (`259t`) and
    rejected-neighbor `BumperF` stay excluded.

Remaining open cases under #966: rigid slot-0 mixed-panel partitioning
(`MAZ_RX7_85` mixed wing/chassis arches and `ACU_IntegraR_01` coarse
m4/m8 mixed Platform/Fender components); `FER_F142_10` open/mixed
mask-8 swinging wings and `Fenders` mixed paint+trim open returns (R3);
and chrome-only, paint-only, or open bumper returns (`CHE_BelAir_57`
front/rear, `ACU_IntegraR_01` mask-16 front).

## Cockpit `backfacingGeo` with real `MATI` parents (confirmed static + runtime, #937)

`fh4.role()` previously dropped every mesh whose DCC material slot stem
(`Tag.Name` metadata in `.modelbin`) was `backfacingGeo`. In Forza's
`MaterialSystemObject`, however, the slot name is only an author-assigned
slot label; the actual shader and material properties come from the
`MATI` blob's parent `.materialbin` path inside the serialized material
instance (`MaterialInstance.stream`).

Across all 759 stock FH4 player scenes (2,761 cockpit LOD0 draws on 600
cars whose slot stem is `backfacingGeo`, `out/survey937/meta.jsonl`):

| Category (`MATI` parent / pass / shader) | Draws | Cars | Outcome |
| --- | ---: | ---: | --- |
| `specificuse/backfacinggeo.materialbin` (`simplediffuse`, 0x11) | 2,598 | 587 | Rejected (true cavity backing; includes all 19/19 covered `mirrorBase` losses) |
| `interior_donotuse/backfacinggeo.materialbin` (`zeroblack`, 0x11) | 1 | 1 | Rejected (true cavity backing) |
| `specificuse/zeroblack.materialbin` (`simplediffuse`, 0x11) | 60 | 46 | Rejected (cavity backing) |
| `specificuse/frame.materialbin` (`simplediffuse`, 0x11) | 24 | 15 | Rejected (cavity backing; 0/24 front-visible in cockpit) |
| Non-opaque passes (`0x38` cutout decals: 8; `0x3c` glass: 1) | 9 | 6 | Rejected (`render_pass != 0x11`) |
| Real `MATI` parent, `0x11`, unresolved swatch & non-chrome metal | 15 | 10 | Rejected (avoids unresolved white fallback) |
| **Real `MATI` parent, `0x11`, resolved colour or `chrome`** | **54** | **31** | **Recovered in cockpit only (34,147 source tris)** |

The 2,683 draws with shader in `{"simplediffuse", "zeroblack"}` match
the four backing parents (`specificuse/backfacinggeo.materialbin`,
`interior_donotuse/backfacinggeo.materialbin`,
`specificuse/zeroblack.materialbin`, `specificuse/frame.materialbin`)
1-to-1 with zero exceptions across all 759 cars.

For cockpit LOD0 draws (`driver=True`) with slot stem `backfacingGeo`,
opaque pass `0x11`, a `MATI` parent filename stem outside
`BACKING_PARENTS = {"backfacinggeo", "zeroblack", "frame"}` (matching the
four backing library paths 1-to-1 across all 759 cars), and a shader
(case-insensitive) outside `BACKING_SHADERS = {"simplediffuse", "zeroblack"}`,
`fh4.cockpit_backfacing_role()` resolves:

- `chrome` on exterior cockpit sections (`forza_materials.is_cockpit_exterior(section_name(kind, part))`)
  directly to `"chrome"` (routed to `GLOBAL_LOD_Chrome` by `CockpitBinding.material()`,
  with unit-square placeholder UVs so `Sheets.uv()` neither allocates an
  unused white swatch nor records `"backfacinggeo"` as unresolved);
- otherwise requires a resolved `swatch()` (keeping unresolved non-chrome
  metals and any unresolved cabin `chrome` rejected so they never fall back
  to flat white), mapping `blackglass`/`gls_limotint` to `"black_glass"` and
  delegating all other materials to `fallback_role()`.

Notable recoveries among the 54 draws / 31 cars:

- `ACU_RSXTypeS_02` and `POR_MecanTurbo_15`: complete `mirrorBaseL/R`
  (`exterior_plastic/plastic_rgh.materialbin`, `ch2diffnormglossalphaemissive`),
  separated cleanly from all 19/19 covered `specificuse/backfacinggeo.materialbin`
  `mirrorBase` losses (e.g. `HON_CivicTypeR_18`).
- `AST_One77_10`: all six `InteriorWindows` opaque trims (`glass*Int`,
  `specificuse/blackglass.materialbin`, `int_simplediffuse`).
- `HOL_CommodoreVK_85`: `Dash/dashStructure_a_LODS0` (2,287 tris,
  `interior_plastic/plastic_textured_001.materialbin`,
  `int_ch2_simplenormalao_glossvar_001`), restoring the entire missing
  dashboard pad and instrument binnacle surround.
- `NIS_SilviaK_92`: `Doors/doorR_a_LODS0` corner weatherstrip
  (`exterior_misc/rubbertrim.materialbin`) and `Dash/dash_a_LODS0`
  (`exterior_plastic/plastic_smooth.materialbin`), while all of its
  `specificuse/backfacinggeo.materialbin` draws remain rejected.

Recovered draws stay cockpit-only (`lods = []`), pass through
`fh4_doors.door_origin` so door-mounted trims keep `DoorSection`
ownership, and are deferred until after the exterior `read_parts` loop
so solid swatch indices in `Sheets.cells` never shift exterior UVs
(keeping `kind 0`, `kind 2`, `kind 3` and `picture.dds` byte-identical
even when a cockpit attachment such as `AST_One77_10`'s
`InteriorWindows` precedes exterior attachments).

Matched paired builds against `bfad3cd3` in `out/verify937/{before,after}`:

| FH4 car | Host | `k0` / `k2` / garage | `k1` visible tris | `k1` MDXN | Rest / Left / Right RGB diff px |
| --- | ---: | --- | ---: | ---: | --- |
| `ACU_RSXTypeS_02` | 274 | SAME / SAME / SAME | 52,403 → 52,688 (+285) | +8,192 B | 1,551 / 686 / 402 |
| `POR_MecanTurbo_15` | 223 | SAME / SAME / SAME | 51,167 → 51,873 (+706) | +18,432 B | 97 / 136 / 152 |
| `AST_One77_10` | 134 | SAME / SAME / SAME | 61,079 → 61,662 (+583) | +18,432 B | 49 / 70 / 5 |
| `HOL_CommodoreVK_85` | 179 | SAME / SAME / SAME | 65,469 → 63,005 (−2,464) | −55,296 B | 49,264 / 70,182 / 17,773 (+433/+91/+203 opaque) |
| `NIS_SilviaK_92` | 229 | SAME / SAME / SAME | 58,808 → 58,937 (+129) | +4,096 B | 3,267 / 620 / 2,716 |
| `HON_CivicTypeR_18` (control) | 274 | SAME / SAME / SAME | 52,186 → 52,186 (+0) | +0 B | 0 / 0 / 0 (`k1` byte-identical) |

Note on `HOL_CommodoreVK_85`: restoring the solid 2,287-tri dashboard
shell occludes behind-the-dash cabin/firewall geometry during
`visible_triangles`, reducing final `k1` triangle count by 2,464 and
`k1` MDXN by 55,296 B while filling 433 previously see-through rest
pixels.

Paired headless VM verification (`vm1-20261225-193724` before vs
`vm1-20261225-194804` after, `ProbeIds 304,305,306,307,308`,
`Palette 0`, `ShotSeconds 3`, both `stage=finished`, `crashed=False`):

- `ACU_RSXTypeS_02` (304, `observe-04.png` before vs `observe-04.png`
  after): road see-through under the left mirror housing is closed by
  the solid black `plastic_rgh` `mirrorBaseL` mount in DriverEye.
- `POR_MecanTurbo_15` (305, `observe-09.png` before vs `observe-08.png`
  after): left `mirrorBaseL` stalk connects the mirror housing solidly
  to the door sill in DriverEye.
- `AST_One77_10` (306, `observe-16.png` before vs `observe-13.png`
  after): `glassLFInt` `blackglass` corner trim closes cleanly in
  DriverEye with zero occlusion or flicker.
- `HOL_CommodoreVK_85` (307, `observe-18.png` after) and
  `NIS_SilviaK_92` (308, `observe-22.png` after): restored dashboard pad
  and right-door `rubbertrim` corner seal render cleanly in DriverEye
  (`vm1-20261225-193724` timed out at `id 307: requesting` after slow
  mid-run VM frames; paired before/after crops for all five cars are
  also verified in packed physical DriverEye renders).

Remaining open under #937: the 15 unresolved non-chrome metal
`backfacingGeo` draws on 10 cars (which lack a decoded metallic albedo
constant in `swatch()`, e.g. `PLY_AtomicPunkBJ_59` exposed engine
`metal_anodized`, `AUD_TypeD_39` `metal_smooth`), plus non-`backfacingGeo`
cockpit drop paths (`gls_clear` opaque `0x11` slots, window overlays and
cockpit damage).

## Rigid bonnet and boot accessories (#1161, confirmed static)

The stock CarScene attachment can be on `<root>` while an individual
exterior mesh moves with a lid. On POR_911GT3RS_16 attachment 57
(`Trunk`), `trunkvent_a.modelbin` mesh `trunkVent_a_LOD3` has bone
index 50, `boneTrunk`. The pinned reader (d126767b,
`scripts/carbin_importer.py` lines 527 and 535) reads the signed mesh
bone index and skinning count. Its skeleton reader (1086–1111)
multiplies the local 4×4 matrix by the accumulated parent transform.
The vent and boot skin have identical names on their bones and match
in all 16 accumulated elements, including rotation and translation.

`section_name` sends the vent to `body`. Its ordinary nearest-surface
vote uses `damage.core.BODY`, which excludes both lids. Keep that vote
through shut-line detection and door assignment. Before recording
membership, give a generic exterior draw the existing host pair of
the unique emitted skin or liner sharing the rigid bind. Match names
case-insensitively and matrices exactly across driving LODs. Require
the attachment kind to agree with the destination. `hood` and
`hoodliner` emit `hooda` (UPVH 4), `trunk` and `trunkliner` emit
`trunk` (5). LAM_LP6704SV_10 reverses the usual bone names.
Keeping all section names preserves the input to
`hierarchy_gen._detect_exterior_panels`, including which lids exist.

Final UPVH pivots also depend on the assigned geometry. In a trial
on POR_911GT3RS_16 the wing lifted the boot pivot from 0.258301 to
0.444824 m when `finalize_host_free_upvh` recomputed it from the
changed panel box. Retain the original triangle votes for mirror
planning and for those boxes at the finest full-entry LOD. Only the
draws and their damage membership follow the lid. On the same car
the final hinge records then match the baseline byte for byte.

This rule covers only direct `boneHood` and `boneTrunk` binds, with
no skinning. It leaves other bones, lamp techniques, independent
sections and missing host pairs on their original routes. A rear
glass draw still has its own glass link. A liner keeps its assembly
identifier for the mask 4 Forzavista replacement.

The #1161 stock survey matched bind and assignment records for all
759 player cars. Across the five driving LODs, 511 cars have 2,424,326
generic triangles with an unambiguous lid and a host panel. These are
source assignments before splitting and Forzavista replacement. A
chassis-only correction would miss 187,023 of them.

| Destination | Cars | From 31 | From 32 | From 33 | From 34 | From 37 | From 38 | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Bonnet (4) | 366 | 992 | 992 | 2,653 | 2,954 | 175,803 | 585,148 | 768,542 |
| Boot (5) | 399 | 2 | 0 | 0 | 0 | 3,627 | 1,652,155 | 1,655,784 |

On POR_911GT3RS_16 the prediction is 4,500 vent triangles, 808 wing,
78 diamond and 38 emblem triangles going to the boot, and 45 badge
triangles going to the bonnet. On MER_C63AMG_12 the 5,866 hood vent
triangles keep role 38 because there is no bonnet panel. The boot
accessories on that car can still move.

In the paired Porsche builds the vent's quantised triangle positions
match 112, 108 and 4 triangles at masks 4, 8 and 16 respectively, in
both merged part 0 and the separate panel. All move from (0,0) to
(19,22) on template 266 and (21,23) on host 240, leaving no matching
chassis triangle. The mask 4 removal render exposes the oil label.
The six host-free builds and legacy Porsche keep their panel lists
and hinge records. The intact exterior and cockpit views compare
pixel-for-pixel equal.

In `ocean-20261227-054556` and `ocean-20261227-061724`, compare
observe-15 for the vent and observe-39/38 for the Mustang bonnet
carrying its two vent inserts. The Porsche bay is too bright in these
captures to read the label. After observe-12 shows a wing leaving
with the boot, a second wing remains (#1218). Trunk attachment 75
has rigid `boneTrunk` meshes only at LOD3/4/5. LODS0 and LOD2 have
two skinning elements and index 0 (`<root>`). A rigid owner cannot
be inferred from those fields.

### Un-boned root lid accessories (#1272, confirmed static)

Some stock FH4 scenes have no `boneHood`/`boneTrunk` bones and no
opening GR2 clips for a lid. On `HON_CivicTypeR_97` every stock
`Hood` and `Trunk` draw (the canonical skins `hood_a`, `trunk_a`,
the liners, and `hoodBadge`, `trunkBadge`, `trunkEmblem`) binds
rigidly to `root` with zero skinning elements. Across all 759 stock
player scenes, all 5,204 stock `Hood`/`Trunk` attachments use
`<root>` identity transforms, so attachment identity alone cannot
distinguish lid-mounted parts from stationary pieces stored in the
same attachment (`HON_NSXR_05` rear badge 798 mm from boot,
`NIS_SkylineGTR_93` rear GT-R badge 246 mm from boot, `MAS_MC12_04`
lower hood latches, `LR_RangeRover_70` rear emblem 364 mm from
boot).

Extend `#1161` only for un-boned, un-animated lids: require at least
one emitted rigid `root` canonical skin (`part == kind` in `hooda`
or `trunk`), zero boned/skinned/non-root draws in that lid section,
and no `Animations/*hood*.gr2`/`*trunk*.gr2` clip in the archive.
Candidate non-light rigid `root` draws in `sections["body"]` from
the matching `Hood`/`Trunk` attachment must have every `|`-joined
mesh token in `{<lid>, <lid>badge, <lid>emblem, <lid>trim, <lid>vent,
<lid>handle, <lid>honeycomb, <lid>diamond}` with at least one
accessory token; any rejected draw carrying a lid-accessory token
(such as `grille_a_LODS0|hoodHoneycomb_a_LODS0` on `BMW_E46M3_05`)
vetoes standalone coarser-LOD draws of that token so ownership never
splits across LODs. Group candidates by `(kind, part)` and take the
unique greatest fixed point of unanimous strict Voronoi proximity:
for every draw and every emitted LOD in an accepted group, every
referenced vertex and every triangle centroid must be strictly closer
(exact Euclidean point-to-triangle distance via `damage.uv._closest`)
to the matching lid section (`hooda`/`trunk`) than to every remaining
non-wheel exterior triangle outside that lid and the accepted set.
Promoted draws and their root skin become `LidSection` entries with
sentinel bind `(kind, "root", (kind,))`, reusing `lid_accessories`
and `#1161`'s box/hinge preservation unchanged.

Across all 759 stock player scenes (verified via `read_parts` +
`lid_accessories` on `ocean` against `master` `7a7f63ce`), this
promotes 1,249 draws / 296,259 triangles across 122 cars (388 bonnet
draws / 104,196 triangles on 61 cars; 861 boot draws / 192,063
triangles on 99 cars; 405 exterior-badge decal draws / 32,859
triangles on 77 cars), preserves all 9,487 existing `#1161`/`#1218`
boned draws, and moves 0 root draws on animated lids. On
`HON_CivicTypeR_97` all 15 badge/emblem draws (2,486 triangles across
LODs 1–5) move to bonnet/boot. `BMW_E46M3_05` keeps its bonnet
honeycomb consistently on chassis across all LODs while moving its
bonnet badge (5 draws) and boot badges/emblems (11 draws).
`HON_NSXR_05`, `MAS_MC12_04`, `LR_RangeRover_70`, and
`NIS_SkylineGTR_93`'s rear `trunkBadge` stay stationary
(`NIS_SkylineGTR_93`'s front `hoodBadge`, 4.8 mm from the hood and
50.9 mm from the nearest competing panel, moves to bonnet).

In five paired `--host-free` builds on `ocean`, both controls
(`HON_NSXR_05` and `LR_RangeRover_70`) produce byte-identical
package members and `car.sp` chunks (outer `.dsfcar` ZIP bytes may
differ only in ZIP timestamps). All three moved cars
(`HON_CivicTypeR_97`, `LOT_Elise111S_05`, `AUD_RS4_06`) keep
byte-identical UPVH chunks, unchanged entry 1 (`render_diff.vehc_digest`
changes only on entries 0 and 2 where packed semantic-9 bytes move),
and zero pixel differences in rest renders (front and rear 3/4),
while moving packed `MODL` semantic-9 pairs from chassis/front
structure to bonnet/boot across mask 2 and full masks 4/8/16 (both
merged part 0 and separate damage panels). Clearing UPVH roles 4 and
5 in `car_render` confirms the Civic's red `H` badges and `TYPE R`
emblem, the Elise's bonnet roundel, and the RS4's Audi rings and
`RS4` emblem detach cleanly with their lids.

## Verification

In `vm2-20261222-231310` observe-10 the I-PACE lacks the triangular
quarter window's divider. In `vm2-20261222-234153` observe-09 the
divider, mirror attachment and door surround are present. The camera
also sees the reflection in the central mirror. The second run
finished without a crash and sampled DriverEye 12 times, reaching
59.5 mph. The baseline car was parked and the second was driving.

All 13 builds in `out/ipace-check/{final,controls-final,extras-final}`
keep the finest exterior detail and use no borrowed cockpit shell or
vertex clustering. They include both BMWs (M3 GTR and 2003 M5),
the Ariel Atom, Napier Railton, LEGO Chiron, VelociRaptor 6x6,
I-PACE, F-PACE, RX-7, MX-5, Mercedes Race Truck, Morgan three-wheeler
and VW ID.R. The seven matched before/after controls change all three
vehicle entries. The garage view changes on all seven. The other six
are additional view and budget checks, without before renders.
The offline cockpit renderer displays damage layers as well as clean
glass. Check normal driving appearance in game. See #937 for remaining
work on overlays and damage.
