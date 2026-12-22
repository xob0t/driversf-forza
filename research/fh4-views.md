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
