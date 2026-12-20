# Native panel playback in DSF PC 1.04

This is the playback half of #823. The stock descriptor inventory and the
fixed-wing exclusion are in [Panel animations](upvh.md#panel-animations).
The codec in [panel_animation.py](../src/dsfforza/formats/panel_animation.py)
does not run during conversion. The diagnostic archive below is disposable.

## Counts and binding (confirmed-static)

The stock size shortcut works because every stock descriptor owns four keys.
The loader at 008902C0 actually sets three consecutive pointers.

| Spec field | Table | End calculation in Driver.exe |
| --- | --- | --- |
| +4884 | descriptors, after the mirrors | 00890377 adds 16 times header u16 +2E |
| +4888 | keys | 00890386 adds 16 times header u16 +26 |
| +488C | lights | 00890395 adds 64 times header u16 +32 |

00898F40 independently sums both counts in 16-byte units. Read +2E even
if the binding at record +28/+29 was cleared. The fixed Rt 12 R in #825
retains a descriptor and four keys but no record requests them. Counting
only bound tracks would misplace its lights.

A descriptor has five little-endian u16 fields (kind, first translation,
translation count, first rotation, rotation count), then six opaque bytes.
Both first indices are relative to the key table. A key is four float32
values (x, y, z, seconds). In all 150 stock hierarchies, translation then
rotation runs fill the table in descriptor order. The codec checks that
packing and preserves the descriptor tail. The last four bytes look like
1.0 on 22 of 23 tracks, but truck 289 differs. No examined evaluator
uses that tail as a switch point or speed scale.

The codec supports kinds 0 through 4 and requires at least two keys per
channel. All stock tracks have two per channel. The VM test below extends
translation to four. Empty or single-key channels remain unverified.
Times must increase from zero after float32 conversion. This also gives
the rotating light controller a positive divisor at 008E7F10.

00876F20 walks **hinges**, resolves each to a record via vehicle+AD0,
skips FF at +28 and checks the kind of each of +29 descriptors from
that first index (00876F93..00876FE4). It dispatches all matches.
There is no role check. A new binding needs a real hinge and geometry
on its transform slot. The body at +1E is optional for ordinary playback
(e.g. 160 record 55). The hinge has its own animation state, separate
from the shader's transform slot and panel-data index. 0089A850
initialises 32 states of stride 8C at the pointer in vehicle+C08.
The dispatcher zero-extends the sum of the first index and the ordinal
at 00876FD5. The light lookup sign-extends the first index at 0088EF5C.
Keep first indices within 0..127 and all selected indices below FF.

## Trigger paths (confirmed-static)

These are vehicle states. A kind can drive multiple panels together.
The conditional branches below are for finite inputs.

| Kind | Consumer and condition |
| --- | --- |
| 1 | 0087D687..0087D710 checks that +2E is nonzero. It raises the speed state (+C50) above **27 m/s** (00DE9654), lowers it below **24.3 m/s** (00E39B4C) only while +C51 is clear. Equality holds the previous state. |
| 0 | 0087D710..0087D769 checks the brake input at [vehicle+1150]+D8 only with +C50 set. 008BCAC1..008BCADB copies it from controls+DC, beside throttle at controls+D8. Above 0.1 (00EC8230) sets +C51 and requests forward. At or below 0.1 clears it and requests reverse. Thus a held air brake delays stowing the speed panel. |
| 3 | 0087D769..0087D7F1 uses the driveline from 008AD620, gear index +98 and throttle +A0. Deploy in a positive gear above 0.5, retract below 0.5 or in a nonpositive gear. 008C2903 indexes the ratio array by +98. 008C3D60 writes the throttle argument to +A0 and applies limits and reverse handling (see [handling](handling.md), “Drive force, drag and coasting”). |
| 2 | Truck 289's rear panel. The Lua binding `GameVehicleResource.setCanCaptureCars` (name at 00E00A5C, function 00652FE0) calls 008D2740 with the boolean. That writes +5E9 and, for +544 == 3, calls 00877260 at 008D27B6. It sets +C54 and requests forward when enabling capture, reverse when disabling it, tracking the open state at +C52. 008D845F reapplies a set flag. This path has not been exercised in the VM. |
| 4 | Rotating lights have a separate path. 0088EF54..0088EFA4 follows a light's ancestor, checking its hinge and first kind. 008E7F10 and 008E83B8 initialise yaw and rate from the first and last rotation y values, divided difference over the last time. With light masks +220 and +228 intersecting, 008E80C0 integrates yaw and 0087B920 writes a Y rotation to that hinge. This does not expose a general headlight open/close track. |

## Evaluation and transitions (confirmed-static)

00899D10 selects one current descriptor per hinge (+88). +87 is direction
(+1, 0, -1) and +80 is elapsed seconds. With the normal start flags,
forward starts at zero and reverse at the larger of the two last key
times. Reversing the same track in flight retains elapsed time. When
the queue flag is set and another descriptor is active, the new index
and direction go into +89/+8A. There is room for one pending request,
which a later request can replace. 0089A810 starts it on completion.
The speed-up call at 0087D6C4 passes queue=false, the speed-down and
both brake calls pass true. The two tracks do not add together.

00899E50 copies the current matrix to +40 and advances or retreats by
1/120 s (00DD6D80) per evaluation. The forward search at 00899F92
finds the first later time. 00899FD1..00899FF9 and 00412CF0 compute
component-wise linear interpolation with (t - t0) / (t1 - t0).
Rotation has its own search at 0089A0D0 and interpolation at 0089A117.
Reverse searches backwards (0089A460 and 0089A5C0). The shorter run
holds its endpoint. Translation gets w=1, rotation gets w=0. Rotation
is a **rotation vector**. 0089A19E takes its length as angle in radians,
normalises the axis above 0.001 radians (00DD6EA8) and calls 00514150
(half-angle sine and cosine). Smaller or equal angles use identity.
The reverse path repeats this at 0089A63D. Forward finishes at or beyond
the last time, reverse when elapsed drops below zero.

For the SLR (226), speed goes from 0 to 20 degrees in 0.6 s. The brake
track starts at 20 degrees and ends at 70 in a third of a second.
At half travel the sampler gives 0.78539816 rad (45 degrees). A writer
should supply the **whole pose** of each state. All four stock paired hinges (three on
225, one on 226) start the brake track at the speed track's end. The
largest measured gaps between sampled endpoints are 1.16e-7 m and
5.21e-7 rad.

## Damage (confirmed-static)

00878940..00878AAA evaluates a hinge even with body state allocated.
After evaluation it resolves record +1E. For a body with state word
+2C >= 1 and a live +34 transform, 00878A5F..00878AA5 writes the body
transform back over the hinge via 00899CA0, selecting body +0 or +50
by bit 6 of +30. This copies the matrix and writes +84/+85, leaving
elapsed time, direction and the queued descriptor alone.
0089BE7C..0089BFB0 also uses the hinge pivot plus
animation translation and the spec +35F0 centre-of-gravity offset
when updating state 1. A detached body's motion cannot be inferred
from the clip alone. Keep collision, pop counts, hinge and damage data
independent of the descriptor binding.

Kind 2 has additional body handling. Unlike the speed, brake and
throttle calls, 00877220 and 00877260 pass a set final flag. For a
bound body, 00877058..008770A5 can then call 0089C330 and increment
vehicle+1398. 00885393 requests closure through 00877220 and sets
+C53. On completion 0087D310 decrements the outstanding count at +C58.
After the last close, +C53 and +C54 together cause a restart. Otherwise
00877100 handles body cleanup. Repurposing this control would bring
those side effects with it.

## Port implications

The 721-car build at 9e7c2aa0 and the source inventory in
[host-free](host-free.md) give different failure modes.

* POR_997Turbo_07 (832, host 240) has kind 1 and a hinge, but all
  790 LOD 1 winga triangles use the chassis. LODs 3 and 4 put 124 and
  92 triangles on the spoiler. Changing the curve cannot fix chase.
* LEX_LFA_10 (host 182) has no tracks. Its spoiler is a child of the
  boot without a hinge. Its LOD 1 winga, lower, suspension and piston
  put 560, 314, 216 and 112 triangles on the boot. Binding the whole
  boot would raise unrelated panels.
* RUF_Rt12R_11 (634, host 240) keeps the disabled binding from #825.
  The fixed assembly uses the spoiler for 3,651 triangles in chase.

For speed panels and throttle vents, first establish the moving source
vertices, rest frame and poses. Author the transform relative to a DSF
hinge. Supply matching speed and brake endpoints for staged wings.
Multiple hinges can share a trigger, as on 225. No branch above selects
left versus right by lateral acceleration (Huayra) or cycles ordinary
panels with the headlight switch. Those inputs need separate evidence
before considering an extension. No ASI change or new trigger is proposed.

### Source poses (offline check against #828 at 6b243dfe)

Use the declaration index and root to identify the clip. Huayra repeats
trigger names. Keep separate mesh transforms until their motion agrees.
For a column-point bind-to-pose matrix M in carbin metres, the vehicle
transform is P M P⁻¹, with P from `dsf_common.Placement`. Its linear part
is diag(-1, 1, -1). For a translation the placement offset cancels.
Porsche winga's reported (0, 57.28, 11.95) mm therefore becomes
(0, 0.05728, -0.01195) m with identity rotation. Replacing only the
deployed translation in stock 240's kind 1 track changed eight bytes.
Writing, reading and sampling at its native 0.6 s endpoint recovered
that displacement within 3.55e-10 m of the rounded source data and
zero rotation. The Porsche's mesh binding and the shape of its
intermediate motion remain independent checks.

For rotation, resolve the parent motion and hinge pivot before extracting
local keys. A vehicle-space matrix translation includes the effect of
rotating about an offset pivot. Copying it into the displacement channel
would count that effect twice. Keep DSF timing separate from source
phase, and check the interpolated motion against the source samples.

## Verification

Applying `write(data, read(data))` to every full-entry NONR/UPVH gave
the following byte comparisons. A bound record can own multiple tracks.

| Inputs | Vehicles | With tracks | Bound records | Tracks | Payloads changed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Vanilla PC | 150 | 13 | 19 | 23 | 0 |
| 9e7c2aa0 ports | 721 | 59 | 71 | 98 | 0 |
| #825 rebuilt subset | 16 | 16 | 10 | 35 | 0 |

The last row includes ten cars with a table but no bound records.
The sampler predicts the local curve at a given clip time. It doesn't
simulate the state machine, float32 clock drift, rendering or damage.
Only the dedicated codec handles non-stock key counts on this branch.
Before integrating it into the converter, update the shared UPVH layout
and any consumers still assuming 20 bytes times header +26.

### Native switch and damage (confirmed-runtime)

VM `vm1-20261220-173732` ran a local shard with stock 240, the 9e7c2aa0
Porsche and Lexus chunks and #825's rebuilt Rt 12 R. A rear follow
camera held the same speeds as clonetest's mph views. The series used
the normal archive plugin for CHNK v4, with no playback changes.

| Shots | Vehicle | Observation |
| --- | --- | --- |
| 16–19 | Stock CTR3 | Stowed at 25.48 m/s, raised at 27.72, still raised at 25.48, stowed at 23.25. This checks both directions of the hysteresis. The precise cutoffs come from the executable. |
| 20–23 | Same CTR3 | At 27.72 m/s the spoiler was up after fullVisualDamage and remained up when forceOpenPanels lifted the cover. The departing cover obscures the spoiler during removeAllPanels. At rest the rear was stripped. All three calls returned successfully. |
| 26–28 | ID 2 Porsche | No deployment on 57/62/57 mph in chase, although its donor deployed in the same run. |
| 30–33 | ID 3 Lexus | Blade stayed flush through the same sequence. |
| 37–38 | ID 1 Rt 12 R | Fixed supports stayed seated at 62 and 57 mph. The first shot (36) was still in chase. |

The world loaded slowly. The observation window ended during ID 1,
before the final queued stock 243 control. There is no distant-LOD
capture here.

### Headless fixture

From the worktree in PowerShell, with the vanilla archive linked, run

```powershell
uv run python tools/re/panel_playback.py
.\tools\wsb\run-series.ps1 -Vm -Archives out/panel-playback.sp -Lights `
    -LuaFiles 'dsfcars\lightstest.lua=tools\re\panel_playback.lua' `
    -ProbeIds '226,240,242,243' -ShotSeconds 3 -WaitSeconds 480 -Labels playback
```

The fixture leaves 147 hierarchies untouched. Replacing the three edited
tables with their originals recovered byte-identical payloads. It uses
stock poses only. The harness supplies real Up and Down inputs twice,
with speed held at 20 then 30 m/s. The shot suffixes `d` and `n` denote
the two drives here, both in daylight. The Lua override never sets lamp
bits or panel transforms. The harness's `3reverse` shot is still moving
forward here with Down held.

| ID | Change in this fixture | Prediction |
| --- | --- | --- |
| 226 | None | A distinct brake pose only in the fast drive |
| 240 | Two additional translation keys (+32 bytes) | Rise in 0.6 s, hold to 6.6 s, stow at 7.2 s even while still fast. The hold is for the camera schedule. |
| 242 | Change kind 1 to 3 | Follow throttle on either drive instead of staying deployed at speed |
| 243 | Bind 240's unchanged track to the hinge-less spoiler (+80 bytes) | Stay fixed on both drives |

### Native control results (confirmed-runtime)

VM `vm1-20261220-175742` finished both drives on all four cars.
`Driver.log` reports 20.00 m/s in phase 90 and 30.00 in phase 91.

* `lights-226-d2brake.png` shows the stowed SLR under braking. At speed
  `n0idle`, `n2brake`, `n5idle` show shallow, steep, then shallow again.
  The brake lamp lights in both brake shots.
* On 242 the spoiler was flush in `d0idle`, raised in `d6throttle` and
  `n6throttle`, then flush in `n5idle`. Changing just the kind moved the
  same panel under throttle control, including below the speed switch.
* On 243 the supports and blade stayed seated through the same sequence.
  The added descriptor and record range alone did not animate the wing.
* The extended 240 payload loaded, but its spoiler was down even in
  `n0idle`. This series missed the predicted raised pose. The first
  capture comes 3 + 2 wall seconds after requesting the fast drive.

### Four translation keys and two rotation keys (confirmed-runtime)

VM `vm1-20261220-181724` used the same archive, clonetest's follow
camera with the fixture's framing, nine updates per view and a one-second
shot interval. The log has twelve samples at 27.72 m/s across the
three fast views, then twelve at 0.00 m/s across the three stopped views.

| Observation shots | Speed | CTR3 |
| --- | --- | --- |
| 04 | 0 mph | Stowed |
| 05–06 | 62 mph | Raised |
| 07–09 | 62 mph | Stowed while the speed trigger was still active |
| 10–11 | 0 mph | Raised as the same curve played backwards |
| 12–15 | 0 mph | Stowed again |

Both ends of the test curve are stowed. The raised intermediate pose
in both directions confirms native playback past the stock key count.
This is a check of pose order. The 7.2 clip seconds elapsed faster
than 7.2 wall seconds here. The screenshots do not measure the number
of evaluations per wall second or the exact time of either transition.

To repeat with the standard clonetest camera and its longer views,
use the same fixture and speed sequence.

```powershell
.\tools\wsb\run-series.ps1 -Vm -Archives out/panel-playback.sp -ProbeIds '240' `
    -Views 'rear+mph0,rear+mph62,rear+mph62,rear+mph62,rear+mph0,rear+mph0,rear+mph0' `
    -ShotSeconds 1 -WaitSeconds 260 -Labels pulse
```
