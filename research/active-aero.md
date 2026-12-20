# Translating rear wing panels (#823)

## Source and controller selection (confirmed-static)

Use [the source survey](forza-animation.md) on the 721-car roster from
9e7c2aa0. Of 54 cars with race clips, 31 explicitly declare a race
wing in CarAttribs and 19 have one RearWing part with
two states, one speed condition in each direction and exactly two unique
clips under one root. Read the edge from the declared default state to
identify opening. The event's input identifies the mechanism. Neither
its MPH values nor its duration enter the DSF keys.

Match the GR2 FullPath leaf to the stock carbin section via
`forza_animation.draws`. Count only sections with indexed triangles.
Require every non-damage leaf to resolve unambiguously. Each supported
leaf stays rigid under its direct parent with a varying position track.
Use the parent's origin in skeleton bind space as pivot. Reject the whole
assembly on an unresolved rotary arm, changing leaf transform, varying
scale or opposite adjacent quaternion controls. Nine of the 19 pass.

Production requires exactly one moving mesh and exactly one native
kind 1 descriptor bound to the host's hinged role 124. Keep both
channel end times and all six opaque tail bytes from that descriptor.
Three of the nine qualify. The LFA, One-77, Beetle, both Corrados and
Carrera GT have no supported controller. No timing or opaque bytes
are borrowed from other cars.

## Pose reconstruction (offline)

In carbin metres let M be the GR2 mesh's bind-to-pose matrix and p
the pivot above. For placement P(x) = A x + b, A = diag(-1,1,-1),
the hinge at P(p) needs displacement A(M(p) - p) and rotation
A R A transpose. The latter reverses the sign of pitch. Only transverse
rigid motion is supported. Check the matrix entries against Rx using
the float32 four-term dot product roundoff scale.

Use a key at each evaluation of DSF's 1/120 s clock (00899E50), including
both endpoints. The source time is the opening XML interval at that
fraction of DSF clip time. DSF plays this curve backwards when stowing.
See [native playback](panel-playback.md) for the speed hysteresis,
direction changes, interpolation, rotation cutoff and damage override.
Clip time is independent of wall time. These samples retain the source
bind-to-first-frame offsets.

The pitch sign also follows from the native matrix builder. At
005141F7..00514203 it stores 2 x w for quaternion (x,y,z,w).
005142D1..005142EF adds that term to 2 y z at matrix +18.
00514313..00514321 subtracts it from 2 y z at +24. The translation
starts at +30. For a positive x rotation these basis vectors take
+y toward +z and +z toward -y. Applied to a point behind the pivot
(negative DSF z), positive pitch raises the trailing edge.

The following comparison used the main carbin's indexed vertices at
each LOD, the baseline report placement, float32 pivots and tracks
round-tripped through `panel_animation.write/read`. For each source
point x, compare P(M(x)) with P(p) + displacement + Rdsf(P(x) - P(p)).
Errors are maximum Euclidean distances across vertices and phases,
in mm. The middle column samples halfway between consecutive keys.
DSF suppresses rotation up to 0.001 radians, affecting the blade and
suspension at small angles. The LOD 0 carbins are separate source
evidence in the inventory. Normal chase and full entries use LOD 1+.

| Section | Triangles at 1/2/3/4/5 | DSF ticks | Key error | Half tick error | Raised pivot up/rear mm | Pitch rad |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| 997 Turbo winga | 790/210/124/92/0 | 72 | 0.00002 | 0.00723 | 57.28/11.95 | 0 |
| Boxster S winga | 476/476/150/0/0 | 40 | 0.00006 | 0.03557 | 57.63/32.88 | 0 |
| SL65 AMG winga | 566/312/108/98/0 | 40 | 0.00001 | 0.04596 | 97.38/72.73 | 0 |

## Serialized output (confirmed offline)

The 997's 790 LOD 1 triangles and the SL65's 566 were on the chassis.
The Boxster already moved with donor 242, whose displacement is
60.83 mm up and 17.36 mm back. The fixed Rt 12 R lacks an in-race
declaration and takes the existing #825 path. The 997's raised pivot
passes 8.96, 28.54 and 48.44 mm up at quarters of the clip.

Web and desktop both use `port_batch.worker` and the same ZIP members.
The optional animation stamp and directory are separate from the files
used in source selection. Missing members skip the animation. XML
and GR2 decoding errors are reported and leave the car on its existing
path. Bind the panel before generating lights because a longer track
moves the light table. A donor plan with stale absolute offsets damaged
descriptors during the experimental work below.

To check the actual serialized parts after building, pass one or more
batch directories to the audit. It reconstructs tracks from the stock
ZIP and vanilla archive, resolves each pair after record insertion and
checks all three s9 corners per indexed triangle on merged, individual
and chase parts against the source counts. The JSON includes all masks,
including shadow, and the sampled displacements and rotation vectors
in quarter steps. The report placement used to project the reference
vertices is rounded to four decimals. The serialized pivots retain
float32 precision, so the resulting errors can differ slightly from
the isolated round trip above.

```powershell
uv run python -m tools.re.active_aero out/native-after
```

## Headless playback (confirmed-runtime)

The SL65 and Boxster ran as IDs 1 and 2 with stock 242 as a control.
VM runs `vm1-20261220-201148` and `vm1-20261220-201456` used the
before and after archives respectively. Both finished without errors.
The probe held 57, 62, 57 and 52 mph twice per car. The log gives
25.48, 27.72, 25.48 and 23.25 m/s. The first and third speeds lie
in the hold band. The second raises and the fourth lowers.

The SL65 stayed flush in before shots 01 to 06. The rebuilt version
was flush in 01, raised in 02, flush after the 52 mph dip in 04,
raised again in 05 and still raised at 57 mph in 06. The Boxster
(09, 10, 12, 13, 14) and 242 (17, 18, 20, 21, 22) cycled in both
builds. The shots establish visible states and repeatability. The
millimetre values above come from the source and serialized tracks.
The 3 s shot interval cannot time individual keys.

The 997 also deployed twice in `vm1-20261220-202208` (12 to 16)
and stayed down in the earlier baseline `vm1-20261220-201836`.
In `vm1-20261220-203043` both the 997 and stock 240 retained a
working wing after boot removal. The 997's short posts appear
unsupported over the bay, a [pre-existing gap](https://github.com/xob0t/driversf-forza/issues/823#issuecomment-7891305658).
See [hierarchy](hierarchy.md) for the matching stowed test.

## Experimental only: LFA on a borrowed controller

Production leaves host 182 unchanged. It has an unhinged spoiler 63
under boot 60 and no descriptors. In an isolated experiment, 225's
kind 1 tracks supplied a possible clock. Records 13, 25 and 72 have
hinges 1, 2 and 19 and bodies 2, 4 and 25. Both channels end at
float32(1/3) seconds and the tail is `58 3f 00 00 80 3f` on all
three. Sharing a speed trigger is possible (00876F20). That fact
does not derive the clock or the opaque tail for a trackless car.
The screenshots cannot establish wall-clock duration. The conversion
has no such fallback.

Experimental source reconstruction used the piston's entire ancestry
once and retained its roughly 3 mm first-frame displacement. All 1,202
LOD 1 triangles originally followed the boot. The experimental chase
binding split them into four groups. LOD 5 also contributed 94 shadow
triangles. The following errors use the experimental clock only.

| Section | Triangles at 1/2/3/4/5 | DSF ticks | Key error | Half tick error | Raised pivot up/rear mm | Pitch rad |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| LFA winga | 560/222/110/58/30 | 40 | 0.13420 | 0.14452 | 168.35/80.00 | 0.284306 |
| LFA winga_lower | 314/0/0/0/0 | 40 | 0.00003 | 0.03383 | 31.03/4.16 | 0 |
| LFA winga_suspension | 216/136/104/64/32 | 40 | 0.22163 | 0.23641 | 168.43/79.89 | -0.001558 |
| LFA winga_piston | 112/64/48/32/32 | 40 | 0.00002 | 0.11418 | 195.52/97.00 | -0.029968 |

In `vm1-20261220-202208` the experimental LFA stowed, deployed at
62 mph, held at 57, stowed at rest and deployed again (01 to 05).
The wing followed the damaged boot in 06 and 07 and disappeared
with it in 08. These results demonstrate feasibility only. The LFA
remains a negative control for the production change.
