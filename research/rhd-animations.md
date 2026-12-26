# Right-hand-drive drivers

Driver.exe 1.04, PC. Addresses below are VAs unless marked as file offsets.
See [cockpit.md](cockpit.md) for the rim IK and [vsct.md](vsct.md) for the
selector table. The two views have independent controllers, skeletons and
animation graphs. Moving the seat moves the origin of each pose. It leaves
the clip's handedness unchanged.

## Seats and graphs (confirmed-static)

I read the type 3 marker records for roles 10 (driver), 11 (passenger) and
47 (steering) in each NONR/UPVH in vanilla Install/dngvehicles.sp, then in
car.sp in 573 built packages. DSF +X points left. Vanilla has 146 left seats,
three trailers without a driver (123, 131, 289) and the centre-seat McLaren
F1 (224). Its seat and wheel X are -2.98e-9 and -3.81e-8 m. No RHD example.

The plugin reads the loaded steering marker at spec+37E0, reached via
vehicle+53C, +8, +AA4 (type 3, 008CE300). Both views use the same reference.
The classification is geometric. Put Tanner on the steering centreline.
If even his left hip is right of X=0 the driver is on the right. The hip
offset is skel_gm LeftUpleg's bind X, +0.09634926 m. This also leaves a
slightly displaced central seat alone. Passenger position is unreliable
on three-seat hosts. TVR_Cerbera has driver X -0.403 and passenger X -0.472.

Of 573 packages, 164 have a negative wheel X. MCL_F1_93 is centred
(-0.000628 m), leaving **163 RHD** and 410 unchanged. The innermost RHD
wheel is BEN_7_Speed8_03 at -0.127936 m. The seat and wheel give the same
classification throughout. RHD rigs number 133 Sport, 27 Saloon, 3 Sport_t,
0 Truck. Their VSCT (+18,+19,+1A) counts are 113 (0,0,0), 16 (0,0,1),
24 (4,2,0), 10 (5,3,0). No package ID or host ID enters the test.

The occupant switch at 00567FB9 (table 00568164) uses VSCT+3. The cockpit
setup at 00559F50 and the shift selection at 005743E0 have no corresponding
right-seat branch. I checked the vanilla Install archives, the installed
Install/character_global.fchunk and character_globalsplit.fchunk, Common,
and the executable. No separate RHD graph, animation spool or selecting flag
turned up. In particular, the names containing Left and Right in the arms
graph describe actions within that graph.

| VSCT | Occupant graph | Hash | skel_gm file offset in global / globalsplit |
| --- | --- | --- | --- |
| 0 | DriverSport | E6305618 | BEFF80 / 9B8F80 |
| 1, 2 | DriverSaloon | 452B5315 | BC9EF0 / 992EF0 |
| 3 | DriverTruck | E828471E | C15680 / 9DE680 |
| 4 | DriverSport_t | 4530568C | BA0550 / 969550 |

Each of the four names occurs for four occupant skeletons in each file.
For example the 25700-byte Sport graph at BEFF80 contains steer, hoh_steer,
hoh_slip_l/r, car_idle, reverse_in/steer/out, shunt_front/behind/left/right
and Intense. None of the occupant graphs has the cockpit gear-change
events. Mirroring the body alone would still leave both fists on the rim.

## Cockpit (confirmed-static)

* 0057454F, 0057455F, 00574574 load VSCT+1A (automatic), +18, +19 into
  driver+CE, +4C, +50, indexing DAT_00F08024 for the latter two. Entries
  0..7 are 2614F404, 2614F404, 3715F405, 2225FB4E, 3109045A, 41104D45,
  8AC4BCAD, 0. The floor event 2614F404 occurs at file offsets D0B648
  and D3D028 in character_global. GearChange_OffScreen (00D9FDC9) occurs
  at CCA510 and D18CE0. The event hash and playing state hash differ.
* 00574130 reads steering (008AF790) at 005741DF into +54, gear (008AD7F0)
  into +58 and shake into +70. Driver+40 points to arms. [arms+DC]+74/+78
  feed +44/+48. 00574A10 handles normal driving. In 00575150 at 005751CC
  the automatic gate suppresses shifts when current times previous (+A4)
  is nonzero. Manual up/down uses the sign of the difference. 005759A0
  onwards dispatches HandBrakeOn CF3D22EF, HandBrakeOff 353522EF, HOH
  left/right 8B84803B/7F8584B5 and slip FBEDEC8E/E8F1D725. 00575470
  handles shift states including Left/RightColumn DC0A0433/1BF5760A,
  Left/RightSteer F1FAFDCA/0BEE0D1F and OffScreen.
* Reverse +54 and additive +70 immediately after sampling (calls 005745FC
  at initialization and 00570CE2 each frame). This precedes the history
  and hand-over-hand side selection. In 005756E0, +A0 approaches target by
  0.05 of the error, +98 slews by at most 0.0075 or 0.015 per step.
  00574770/005748E0 map ordinary steering s to D3E12350 = 0.5 + 2s
  and angle 6.982222s radians. Beyond |s| = 0.25 the base saturates
  at about 100 degrees. 00574DA7/00574DCF choose 4D2A2F89/59292B2F,
  with A48DA3ED = (|s| - 0.25) * 4/3. Reversing only the finished pose
  would give the wrong turn and the wrong hand crossing the rim.
* 00575AD4 calls 00514150 to build the axis-angle matrix. 00573E10 at
  00570D5C advances the graph, stores current/previous matrices at arms+4/+44
  and copies release weights +AC/+B0 to +34C (left) and +350 (right)
  at 00573ECB/D1. Transpose only the current rotation to restore the
  physical wheel angle and swap the two releases. Leave the hub translation
  and already corrected previous frame alone. 005676FF evaluates skin into
  01214400. Reflect before rim IK. 00566FD0 then counter-turns released
  joint ranges and DSF uses wheel joint 1 and the interpolated matrix.

## Occupant (confirmed-static)

0057DC50 at 0057105A reads steering via 008CE950 into +70. Controller
+60 points to the body, +90 marks the driver and +92 skips processing.
Restrict the change to seat zero (body+364) and a paired skeleton.
Negate +70 before 0057E9A0. At 0057E9D3..0057EA73 +7C/+80 approach
(1+s)/2 by 0.2 per step (D3E12350, 777CBBF4). Side state +8C and
1F2D5E8C, 20262492, 212A7E86 then follow the reversed input. 0057F140
forms -(2 * [+7C] - 1) times a speed-dependent scale in +84. Undo that
sign at 005710DC before 0057DFB1 calls 008CE980 (wheel +AA0, previous
+A9C). No steering value in the vehicle physics is changed.

Two other directional signals need compensation. 0057DD09 copies lateral
impact into +50. 0057E953 selects side shunts from its normalized sign,
so negate this component before dispatch. 0057ECDA projects filtered
acceleration onto (-forward.z, 0, forward.x), clamps to +/-6 and divides
by 6. The packet stores (1+lateral)/2 as the first component of 938DCBF9
and again as DBCF3747 (0057EE70/AB and 0057EF9E/D3). Replace each by
1-x and keep longitudinal 2F250D44. Packet records start at +64, stride
8, count +A4, value index at record+4 into floats at +A8 (0057E780,
00575AF0, 0057DF60). This also covers the return to neutral.

## Pose and bind frames (confirmed-static)

In character_global the name starts at skeleton+30+70j, parent at +54+70j,
name hash (00BC9340) at +58+70j and inverse bind at +80+70j. All offsets
are hex. Pair Left/Right prefixes and _L/_R suffixes, keeping central
joints. Require the hashes, involution and mapped parents to agree.

| Skeleton / file offset | Joint layout | Largest reflected bind pivot error |
| --- | --- | --- |
| skel_ica 9DDE60 | Steering_Root 0, Wheel_Root 1, right 2..23, left 24..45. Hand, Forearm, Arm, Shoulder at 2/18/20/22 and 24/40/42/44 | 0.215 mm |
| skel_gm 9DA980 | Hips 0, Head 5, face 6..10 to 18..14, left Shoulder/Arm/Forearm/Hand 19/20/21/24, right 36/37/38/41, legs 53..55 and 56..58, fixedpoint 59 | 0.662 mm |
| skel_gf 9DC3F0 | left 4..20, right 21..37, Head 39, face 40..44 to 52..48, legs as gm | 0.149 mm |
| skel_im 9D8850 | right Arm/Forearm/Hand 2..4, left 5..7, 16 joints | 0.034 mm |
| skel_if 9D8120 | left 2..4, right 5..7, 16 joints | 0.081 mm |

The cockpit chains hang from the hands. Occupant chains start at the hips.
00BCA840 produces model M and skin K = M B^-1 for bind B. For destination
i and opposite j let b be the model-space bind pivot and S = diag(-1,1,1).
Use the source skin rotation R and translation t. The destination is

    R' = S R S                 (x,y,z,w) -> (x,-y,-z,w)
    t' = S (R b_j + t) - R' b_i

Thus the destination pivot lands exactly at the reflected source even
with the measured bind asymmetries. Both reflections together give
determinant +1. Using skin deltas removes the source rest axes. Multiplying
by the destination bind reinstates its own axes. The mesh stays unchanged.

005650A0 first builds the occupant at 005652FB. Recover M_i = K'_i B_i
and local_i = inverse(M_parent) M_i (root local = model). DSF may aim
the head in world space and rebuild at 00565910. That second build already
has mirrored locals. Apply rim IK on both builds, reflecting only once.
This covers the ordinary queued driving path. Explicit scripted overrides
outside that queue (00568A86) have not been changed.

## Choosing a path

* A native handedness selector would preserve the entire driver pipeline
  but neither the stock roster nor the graph selection code supplies one.
* Duplicating clips offline or injecting them would require maintaining the
  transitions and bindings across both archives and all rig variants.
  Steering, release weights and the missing body shift still need code.
  The repo cannot distribute modified game animations.
* Runtime reflection reuses the live blend, including idle, reverse and
  hand-over-hand motion. It costs one pass over paired joints plus model
  and local reconstruction on the first body build. The existing hands
  hooks and the new controller call sites are byte-checked per view.
  The switch is [hands] rhd_mirror, under enabled and (for bodies) chase.

For the player's exterior floor shift and handbrake On/Off, sample the live
cockpit graph once more into private storage only in those states. 008609D6
interpolates previous*(1-t) + current*t, so t=1 corresponds to the current
matrix. Reflect the right fist, transform by arms+4, then inverse-transform
by the occupant seat. Transfer the target with the complement of the
existing rim proximity weight. The same two-bone solver preserves lengths
and clamps unreachable targets. This transfers position only. It retains
the occupant hand orientation and does not locate an individual gear knob.
The two local players have separate samples under the rig lock. The worker
requires the same live attached vehicle. AI occupants receive the reflected
body graph without synthetic shifts. No extra graph evaluation runs for
LHD, paddle shifts or ordinary steering.

## Checks (confirmed-runtime)

All game runs here used ocean on 2026-12-26. Prefix each time with
`ocean-20261226-`. The probes used the prebuilt FH1 packages, hands debug
logging and a shortened clonetest with a close front camera following the
car. For the gear sequence the probe also used the harness speed setter
in 5 mph steps up to 90 mph under throttle. The road bends into a barrier
on the first pass, so the close view repeats the ramp. This tests animation
selection and presentation, not the shift speeds of the car.

* 064149 vs 064338, Skyline GT-R V-Spec II (304) and One-77 (305).
  The Skyline's hand off the wheel changed from right (-0.314, -0.301,
  -0.130) to left (+0.311, -0.275, -0.120) in arms space at two sampled
  points in the clip. Rim IK weight zero for the reaching hand. The
  One-77's resting grips remained (-0.132, 0.105, 0.048) and (0.140,
  0.099, 0.043) before IK, corrected 1.2 and 1.3 cm in both runs.
* DBR1 (304), 064420 Left and 064425 Right. The first row of the
  restored cockpit matrix was (-0.17385, -0.91131, -0.37321) and
  (-0.17385, 0.91459, 0.36510). Opposite 100-degree turns about the
  same column. Front and cockpit shots show the hands following the
  turn. The graph still lifts a hand during hand-over-hand steering.
* 063830 baseline, 065222 first exterior transfer, 065906 cockpit and
  070216 exterior speed ramps, 070344 high side view. Both controllers
  used the same floor reach through gears 1, 2 and 3. In 070216 at
  04:04:47.435 UTC (gear 2), the post-IK occupant left fist reached
  (+0.058, 0.044, -0.398) m in car space, inboard of wheel X -0.271.
  Compare 070344 frames 17 and 18. The right hand remains on the wheel.
  The left fist moves beside the left thigh, without an inverted sleeve.
  The exact knob position is not a constraint on DSF's off-screen clip.
* 070813 Down. The gear sample went to 0. Tanner looked back over his
  left shoulder toward the passenger seat (frames 10..17), right hand
  on the wheel. The arms graph entered HandBrakeOn after the initial
  floor reach. The mirrored body graph's own reverse grip was already
  within about 2 cm of this target. 070820 Space at a held 22 mph also
  entered HandBrakeOn. The occupant's left fist settled at (+0.053,
  0.057, -0.392) and the right hand stayed on the wheel in both views.

The ASI offline self-test maps the executable. It checks opposite pairs
and invalid parents, a nonsymmetric bind, reflected directions and pivots,
two reflections, a second 00BCA840 build, steering and release restoration,
the two lateral parameters, centre-drive exclusion and a reachable target
beyond the rim correction cap. The game captures exercise Sport. The other
rig families and split-screen graphs were checked statically.
