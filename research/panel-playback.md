# Native panel playback in DSF PC 1.04

This is the playback half of #823. The stock descriptor inventory and the
fixed-wing exclusion are in [UPVH](upvh.md) (PR #825, commit 46a60a5e).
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

00876F20 walks **hinges**, resolves each to a record via vehicle+AD0,
skips FF at +28 and checks the kind of each of +29 descriptors from
that first index (00876F93..00876FE4). It dispatches all matches.
There is no role check. A new binding needs a real hinge and geometry
on its transform slot. The body at +1E is optional for ordinary playback
(e.g. 160 record 55). The hinge has its own animation state, separate
from the shader's transform slot and panel-data index. 0089A850
initialises 32 states of stride 8C at the pointer in vehicle+C08.

## Trigger paths (confirmed-static)

These are vehicle states. A kind can drive multiple panels together.
The conditional branches below are for finite inputs.

| Kind | Consumer and condition |
| --- | --- |
| 1 | 0087D687..0087D710 checks that +2E is nonzero. It raises the speed state (+C50) above **27 m/s** (00DE9654), lowers it below **24.3 m/s** (00E39B4C) only while +C51 is clear. Equality holds the previous state. |
| 0 | 0087D710..0087D769 checks the brake input at [vehicle+1150]+D8 only with +C50 set. 008BCAC1..008BCADB copies it from controls+DC, beside throttle at controls+D8. Above 0.1 (00EC8230) sets +C51 and requests forward. At or below 0.1 clears it and requests reverse. Thus a held air brake delays stowing the speed panel. |
| 3 | 0087D769..0087D7F1 uses the driveline from 008AD620, gear index +98 and throttle +A0. Deploy in a positive gear above 0.5, retract below 0.5 or in a nonpositive gear. 008C2903 indexes the ratio array by +98. 008C3D60 writes the throttle argument to +A0 and applies limits and reverse handling (see [handling](handling.md), “Drive force, drag and coasting”). |
| 2 | Explicit open/close state +C52, including 00877220 and 00877260. 0087D310 decrements the outstanding counter +C58 and can restart the animation or call 00877100 for body cleanup. The stock example is truck 289's rear panel. The caller at 008D27B6 gates on +544 == 3. The gameplay event behind that value remains unverified. |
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
At half travel the sampler gives 0.78539816 rad (45 degrees). A writer should supply the
**whole pose** of each state. All four stock paired hinges (three on
225, one on 226) start the brake track at the speed track's end. The
largest measured gaps between sampled endpoints are 1.16e-7 m and
5.21e-7 rad.

## Damage (confirmed-static)

00878940..00878AAA evaluates a hinge even with body state allocated.
After evaluation it resolves record +1E. For a body with state word
+2C >= 1 and a live +34 transform, 00878A5F..00878AA5 writes the body
transform back over the hinge via 00899CA0, selecting body +0 or +50
by bit 6 of +30. 0089BE7C..0089BFB0 also uses the hinge pivot plus
animation translation and the spec +35F0 centre-of-gravity offset
when updating state 1. A detached body's motion cannot be inferred
from the clip alone. Keep collision, pop counts, hinge and damage data
independent of the descriptor binding.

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
with speed held at 20 then 30 m/s. The shot suffixes kd and kn denote
the two drives here, both in daylight. The Lua override never sets lamp
bits or panel transforms.

| ID | Change in this fixture | Prediction |
| --- | --- | --- |
| 226 | None | A distinct brake pose only in the fast drive |
| 240 | Two additional translation keys (+32 bytes) | Rise in 0.6 s, hold to 6.6 s, stow at 7.2 s even while still fast. The hold is for the camera schedule. |
| 242 | Change kind 1 to 3 | Follow throttle on either drive instead of staying deployed at speed |
| 243 | Bind 240's unchanged track to the hinge-less spoiler (+80 bytes) | Stay fixed on both drives |
