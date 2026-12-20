# Source lamps and DSF switches

## FM4 window stops (#512, #816)

**Confirmed-static.** The main carbin's `interior` section places a lamp
in the cabin even when the chase view replaces the surrounding trim
([cabin-mounted lamps](cockpit.md#cabin-mounted-lamps)). For centre rear
emitters there, DSF has a direct example. In the vanilla archive,
`dsff lights table <archive> --id 249` gives the Cygnet's centre window
lamp at (0, 0.80, -1.36) m, ID 8, flags `0x02060001` (Brakes). Its four
side tails are `0x18060001` (Brakes + DaytimeRunning). Across vanilla,
75 centre red brake pieces cross x = 0 and no running tail does
([centre lamps](lights.md#centre-lamps-and-the-high-stop-lamp)).

FM4's `tail_light` glow uses the brake input, including on the sides
([shader table](forza-lenses-re.md)). Use the mounting section to
identify the window stop among those brake emitters. After rejecting
bars joined to the sides, give rear centre cabin tails Brakes at each
source LOD. Keep the old height calculation and its original sample
for all other mounts. The Forte Koup changes section from `interior`
to `body` between LOD 1 and 2. The Skyline 350GT has separate wing and
window stops. A side tail can also be in the cabin section, as on
`MAZ_RoadsterMazdaspeed_01` at LOD 5 (five triangles per side).

**Roster check.** On `d486b5d2` and with the change, take the cached
main carbins (prefer FH1 for the duplicate 370Z), stock body, original
atlas texel sampler, wheelbase midpoint at z = 0. Compare `LampPlan.build`
before allocation, including all LOD measurements and triangle keys,
using section names in place of runtime object IDs. Of 546 FM4 and
175 FH1 cars, only `AST_Cygnet_11` changes. There are 66 FM4 cars with
rear centre cabin emitters over all LODs, 63 at LOD 1. The count with
brake-only cabin centres goes from 65 to 66. Across all FM4 mounts,
306 to 307 cars have a centre stop and 17 to 16 still have centre tails.
All nine FH1 cars with cabin tail techniques already use brake-only
`tail_light`. Local survey outputs are `out/baseline.jsonl` and
`out/proposed.jsonl`.

The Cygnet places four triangles on `interior / tail_light` at each of
LODs 1 through 4. The centre is at y = 0.802 m and the side lamps at
0.740 m. The 62 mm rise misses the old 80 mm cutoff. The DSF type table
(`0x008E6C80`, [lamp levels](lights-re.md)) predicts a switch from 0.2
to 0 under mask 4, and unchanged level 1 under mask 6.

**Render check.** Build the Cygnet on 249 with generated lights. The
window changes from ID 2 to 4 and the sides from 3/4 to 2/3 as the
priority order changes. At 1200 × 675, rear lamp audit box, yaw 180°,
pitch 6°, distance 1.6, compare the physical exterior under masks 0,
4 and 6. All 765 changed pixels under 4 belong to the DSF window lamp.
At the 747 visible source lamp pixels the peak linear running increment
falls from 0.18064 to 0. Both full off and brake frames match exactly.
Peak brake increment above off stays 0.90319. The chunk stays 7,593,984
bytes. See `out/window-check.log` and `out/rc/window/diff.json`.

## Independent references for grouping (#515)

**Confirmed-static, main carbin headers.** The `CCarLightData` layout
in carbin-garage's FM4_CARBIN_MASTER (section 4) suggests where to look.
Check the actual versions, big-endian. All 546 FM4 main files start with
2. At `0x154` they go straight into the common header (`16, 16, 1` as
three u32s). All 175 FH1 files start with 5 and have a u32 count at
`0x154`, then 32-byte flare records from `0x158`. Predict the next
header at `0x158 + 32 * count`. It starts with `17, 16, 1` on all 175.
The 2,430 records (4 to 24 per car) can be read as `>3f3h14B`.

* XYZ at +0, direction at +12, index at +18, bulb at +19, side at +20,
  function at +21, RGB at +22. Treat labels as the reference layout's
  interpretation. Even the side byte disagrees with the sign of x on 45
  records. The function values are 1 (1,290), 2 (527), 4 (422), 8 (74)
  and 16 (117). All 2, 4 and 16 records are at negative z. The 8 records
  occur on just 18 cars. These values are in Forza's own namespace.
* On each FH1 side (1 or 2), count distinct positive-z positions for
  function 1, and separately distinct indices. Compare to the number of
  front head groups in the source plan. Counts agree on 8 of 350 sides
  by position and 200 by index. All 328 single-head sides have at least
  two positions. On the 250 GTO the front pair of positions per side is
  only 20 mm apart along z, with identical x, y and index. Neither
  identifies the two front indicator pieces (24 and 36 left triangles
  in `body / indicator_left`). The car has no function 8 record.
* FH1 370Z has three left rear positions each for 2 and 4. The three
  red records per function overlay one tail group with 48 `taillight2S`
  triangles. The current native path treats passive covers separately.
  A flare position alone cannot bind the cover to the emitter.
* In the disc and merged DLC databases, `CarPartPositions` has exactly ten
  rows per car (PartId 0 through 9, join Ordinal to Data_Car.Id) on all
  721 cars. On FM4 `MAZ_16_B09_10` the rear pair (2, 3) has |x| = 0.787 m,
  between the two strips at 0.662–0.687 and 0.886–0.912 m. The header
  has no FH1 flare array. The stock car attributes reference light parts
  for drops and animation. The build reports in the Mazda, Ferrari, 370Z
  and Viper #126 source archives point to build logs outside the archives.

No independent triangle-to-housing reference emerged from these fields.
Keep the [existing fallback](lights.md#can-mesh-boundaries-define-a-lamp).
The next check is the consumer of the FH1 flare index and damage bytes,
specifically whether they ever select a mesh or just control the sprite.
Local checks used `out/flares.py`, `out/merged.py` and `out/metadata.log`.

## Viper headlamp area (#416)

**Confirmed-static, native backing.** On FM4 `DOD_126_ViperGTSR_03` the
plan gives all six head groups `0x1D`. The car has no dedicated position
lamps. `LampPlan.set_daytime` decides for the whole car. In
`lamp_shaders._resolve_backing_glow` the FM4 head technique gets mask
mode 2 (uniform), normalized running level 0.1 and a single gain of
`mean(DAY_HEAD_ALPHA) / 255` = 0.503199. That existing fit is independent
of cluster count. The built backing stores running RGB (2.516, 2.40934,
1.91339) before lens multiplication.

**Prediction and check.** Assigning all three pairs to one pair's slots
should leave steady running emission unchanged. On ID 3 in `out/before`,
redirect the backing triangles in the loaded scene from IDs 7/8 to 0
and 9/10 to 1. The mask 4 image is identical, maximum linear difference
0. This tests emission only. A real merge can change flare positions
and breakage.

At the default front lamp audit camera (400 × 225), count pixels in
the union of the lamp masks where the largest channel of the mask 4
minus mask 0 linear difference exceeds the audit's 0.03 floor. Restore
the original slots and zero the running upload for all but one pair in
turn. Of 1,847 lit pixels, 998 come from the bumper squares (68 triangles
per side), 556 from the body lamps (54) and 293 from the round bumper
lamps (56). See `out/viper-gates.py` and `out/gates.log`.

With every drawn group available as an owner, 79 FM4 and eight FH1
plans have multiple daytime head groups on at least one side. Both
GTS-Rs and `FER_89_F430GT_10` have three per side. No vanilla vehicle
has more than two front `0x1D` entries in total. Vanilla 286 combines
`0x01` and `0x1D` on each side. Donor 182 has two `0x01` entries and
separate `0x03` positions. Neither supplies a switch assignment for the
Viper race car's auxiliary lamps. FM4 has no running glow for `head_light`.
Leave the switches and the existing gain unchanged.
