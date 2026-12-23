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
a door. Leave it out. Keep the stricter paint-only fender rule.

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
