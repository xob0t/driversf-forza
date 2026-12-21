# Active rear wings (#823)

## Source and controller selection (confirmed-static)

Use [the source survey](forza-animation.md) on the 721-car roster from
`9e7c2aa0`. Of 54 cars with in-race clips, 31 declare a race wing in
`CarAttribs.xml` (`inrace="true"` or `"1"` with `"wing"` in `rootbone`).
`active_aero.stages` reads the unique `<Part Name="RearWing">` state
machine in `CarAnimationEvents.xml`:

* **Reversible speed wing (`kind 1`)**: from `DefaultState`, a unique
  outgoing trigger conditioned solely on `(SpeedMPH, GreaterOrEqual)` to
  a deployed state, with a unique return trigger conditioned solely on
  `(SpeedMPH, StrictlyLess)`. Excludes speed-window wings (`FER_Enzo_02`,
  which retracts at 138 mph), NASCAR reverse-speed roof flaps
  (`CHE_2_MonteCarloSS_11`, `FOR_1_Fusion_11`, `SpeedMPH <= -40`),
  throttle hood vents (`CHE_Chevelle_70`), and lateral-G `PhysicsPart`
  sliders (`PAG_Huayra_12`).
* **Staged air brake (`kind 0`) on top of speed**: an optional outgoing
  trigger from the deployed speed state conditioned on
  `{(SpeedMPH, GreaterOrEqual), (BrakeInput, GreaterOrEqual)}` with a
  return trigger containing `(BrakeInput, StrictlyLess)` (`MCL_MP412C_11`,
  `BUG_Veyron_09`, `BUG_VeyronSS_11`; higher top-speed states such as
  `DownforceThree` stay outside DSF's single speed bit `+C50`).
* **Pure speed-gated air brake (`kind 0` only)**: from `DefaultState`, a
  single outgoing trigger conditioned on
  `{(SpeedMPH, GreaterOrEqual), (BrakeInput, GreaterOrEqual)}` with a
  return trigger on `(BrakeInput, StrictlyLess)` (`MER_SLR_05`,
  `SSC_UltimateAero_10`, `MCL_F1_93`). In `Driver.exe`, `0087D693` checks
  only that header `+0x2E` (`anim_descriptors`) is nonzero, and `0087D6C9`
  sets `+0xC50 = 1` above 27 m/s even when no `kind 1` descriptor exists,
  enabling `kind 0` at `0087D710` above `BrakeInput > 0.1` (matching
  vanilla 224).

Match every drawn non-damage GR2 mesh under the wing root to its exact
carbin section via `forza_animation.draws` (counting only sections with
indexed triangles in the main `.carbin`; LOD0-only meshes such as
`MER_SLSAMG_11` `winga_arm2_LOD0` have no draw in main `.carbin` and need
no DSF panel). Require unambiguous 1-to-1 mesh-to-section ownership and
constant scale along each mesh's bone chain. For each drawn mesh, use its
direct parent bone's bind origin as the DSF hinge pivot (`path[-2]`,
falling back to the leaf if depth 1).

## `Driver.exe` clock, descriptor padding, and trackless hosts (confirmed-static)

Static disassembly of `Driver.exe` PC 1.04 resolves the open questions
from #837 for trackless hosts and newly added descriptors:

1. **Descriptor tail bytes `+0x0A..+0x0F` are unread exporter padding.**
   An exhaustive check of all 11 references to `spec+0x4884`
   (`anim_descriptors`) in `Driver.exe` (`00890371`, `008908F5`,
   `00876FC9`, `00877179`, `0088EF71`, `008E7F24`, `008E83B2`, `00899D38`,
   `00899D93`, `00899EFC`, `0089A379`) shows that only the five u16 fields
   at `+0x00, +0x02, +0x04, +0x06, +0x08` are ever read. Across all 12 of
   12 animated vanilla vehicles with mirrors (`139, 160, 188, 202, 224,
   225, 226, 240, 242, 279, 287, 302`), `desc[0][10:16]` is byte-for-byte
   identical to `last_mirror[10:16]` (leftover bytes of the preceding
   16-byte mirror `vec4` in Reflections' exporter buffer; truck `289` has
   no mirrors and holds unrelated leftover bytes). Newly authored
   descriptors therefore write `b"\x00" * 6` with zero borrowed bytes.
2. **Trackless hosts acquire controllers automatically.** At `0087D687..0087D697`,
   the vehicle trigger checks only `word ptr [upvh_hdr + 0x2E] > 0`. On
   the first trigger, `00876F28..00876F65` lazily allocates the 32-slot
   hinge animation state pool at `vehicle+0xC08` via `00888900` and
   initialises all 32 slots (`0087E900` -> `00899CD0`). `00876F93..00876FE4`
   then walks every hinge in `0..hinge_count-1`, looks up its UPVH record
   via `vehicle+0xAD0`, and dispatches every descriptor in its `+0x28/+0x29`
   range matching the requested `kind`. No host flag outside UPVH is used.
3. **120 Hz simulation clock (`1 clip second = 1 wall second`).** The
   fixed-timestep simulation step `00538270` (`dt = 1/120 s = DAT_00DD6D80`
   at `005383FC`, vtable `00DE3254`) calls `008897F0` -> `00888F30` ->
   `0087D540` (triggers) before physics and `00889800` -> `008890E0` ->
   `0087D920` -> `008795C0` -> `008788F0` -> `00899E50` once per 120 Hz
   tick after physics. `00899E50` advances or retreats `elapsed` by
   `DAT_00DD6D80` (`1/120 s`) per call, so `1.0` clip second equals `1.0`
   wall second in normal play. (In `vm1-20261220-181724`, `clonetest`'s
   per-frame Lua velocity override called `008796B0`/`008797A0`, which
   additionally calls `008788F0` twice when flags bits 14 and 15 are
   clear, explaining why the 7.2 s test pulse ran faster than wall time
   during scripted speed holds.)
4. **Timing source.** When the host's own role-124 spoiler already binds a
   matching native `kind 1` or `kind 0` track, its native tick count and
   padding tail are preserved (keeping the #837 ports' native timings,
   pivots, and bindings unchanged; switching from `atan2` to Shepperd's
   SO(3) log changes only 1 float32 ULP, `1.78e-15 rad`, on `POR_997Turbo_07`'s
   near-zero rotation keys).
   When the host has no native track of that kind (trackless hosts and
   `BUG_Veyron_09`'s added `kind 0` air brake on host 279), the tick count
   is derived directly from Forza's `Trigger/@Duration` in wall seconds:
   `ticks = round(duration * 120)` with `tail = b"\x00" * 6`.
5. **Spoilers with CHMSL light children.** `independent._spoiler` allows
   type-17 light children on the role-124 spoiler (hosts `225`, `274`,
   `275`). When allocating multi-part children, existing type-17 light
   children remain first under the spoiler owner and new type-1 panel
   children follow after (`research/hierarchy.md`).

## 3D rotation encoding and `arm3`/`arm1` LookAt flips (confirmed-static)

In carbin metres let `M` be the GR2 mesh's bind-to-pose matrix and `p`
its bind pivot. For placement `P(x) = A x + b`, `A = diag(-1, 1, -1)`,
the hinge at `P(p)` needs displacement `A(M(p) - p)` and rotation matrix
`R_dsf = A R A`.

Disassembly of `Driver.exe` `00514150..00514328` confirms that DSF's
axis-angle builder converts any 3D rotation vector `rv = theta * u`
(`|rv| > 0.001 rad`) to quaternion `(u sin(theta/2), cos(theta/2))` and
stores the exact row-vector transpose of the standard right-handed
column-vector Rodrigues matrix `R_col(u, theta)`:

* Row 0 (`+00..+08`): `[1 - 2y^2 - 2z^2,  2xy + 2zw,        2xz - 2yw]`
* Row 1 (`+10..+18`): `[2xy - 2zw,        1 - 2x^2 - 2z^2,  2yz + 2xw]`
* Row 2 (`+20..+28`): `[2xz + 2yw,        2yz - 2xw,        1 - 2x^2 - 2y^2]`

`active_aero._rotvec` checks orthogonality (`max|R^T R - I| <= 1e-4`,
`det R > 0`; across all 54 in-race Forza models, rigid GR2 deltas satisfy
`max|R^T R - I| <= 1.52e-6`) and extracts `log(R_dsf)` using Shepperd's
singularity-free matrix-to-quaternion method. `_align_rotvec` selects the
closer of `theta * u` and `(theta - 2*pi) * u` to the preceding key so
rotations crossing `pi` stay on one continuous branch without drifting
past `2*pi`.

**Why four format-1 bones (`opposite_controls`) jump by 180 degrees.**
Inspection of the raw format-1 (`DaK32fC32f`) orientation controls on
`bone_winga_arm3_LOD0` (`MER_SLSAMG_11`, `AUD_R8_08`, `aud_r8v10_10`) and
`bone_winga_arm10_LOD0` (`MIN_CoupeJCW_12`) confirms that `forza_gr2.py`
is exact: Turn 10's 3ds Max LookAt IK rig flipped each bone 180 degrees
around its own symmetry axis mid-deploy (`R_xx` jumps from `+1` to `-1`
while `R_yz` stays aligned with the linkage, swapping the symmetric left
and right rods), causing Granny's B-spline fitter to exhibit Gibbs
ringing (`||q||` up to `1.405`), which in turn forced Granny's compressor
to fall back from `D4n` to uncompressed format-1. With Shepperd's log and
bounded branch alignment, all four meshes match Forza's GR2 poses to
`<= 0.22 mm` at every `1/120 s` engine tick and `<= 0.0001 mm` deployed
(the single 1-tick step across the GR2 flip still produces a large
midpoint difference between adjacent ticks, which `00899E50` never
evaluates).

## Roster survey (721 cars, offline float32 round trip)

Running `active_aero.groups` and `independent.allocate` across all 721
cars of `9e7c2aa0` enables **21 active-aero cars** (up from 3 in #837;
77 tracks across 67 moving panels), leaving all 700 other cars untouched:

| Car | Host | Meshes | Tracks (kind: ticks) | Worst tick mm | Worst deployed mm | Notes |
| --- | ---: | ---: | --- | ---: | ---: | --- |
| `POR_997Turbo_07` | 240 | 1 | `1:72` | 0.0000 | 0.0000 | Unchanged from #837 |
| `POR_BoxsterS_10` | 242 | 1 | `1:40` | 0.0001 | 0.0001 | Unchanged from #837 |
| `MER_SL65AMG_09` | 279 | 1 | `1:40` | 0.0000 | 0.0000 | Unchanged from #837 |
| `BEN_Continental_04` | 279 | 4 | `1:40` | 0.0440 | 0.0000 | Blade + lower + 2 arms |
| `BEN_CONTINENTALGT_11` | 279 | 4 | `1:40` | 0.0525 | 0.0000 | Blade + lower + 2 arms |
| `BEN_ContinentalSS_10` | 279 | 4 | `1:40` | 0.0678 | 0.0000 | Blade + lower + 2 arms |
| `MER_SLSAMG_11` | 226 | 4 | `1:72` | 0.0640 | 0.0001 | `arm2` LOD0-only; `arm3` LookAt flip (`0.0153 mm` tick) |
| `AUD_R8_08` | 139 | 5 | `1:40` | 0.0908 | 0.0001 | `arm3` LookAt flip (`0.0002 mm` tick) |
| `aud_r8v10_10` | 139 | 5 | `1:40` | 0.0550 | 0.0001 | `arm3` LookAt flip (`0.0000 mm` tick) |
| `BUG_Veyron_09` | 279 | 4 | `1:40, 0:48` | 0.0664 | 0.0002 | Native speed + XML 0.4 s air brake |
| `BUG_VeyronSS_11` | 214 | 5 | `1:120, 0:48` | 0.2841 | 0.0358 | Trackless host; XML 1.0 s speed + 0.4 s air brake |
| `MCL_MP412C_11` | 225 | 3 | `1:40, 0:40` | 0.0731 | 0.0007 | Host 225 CHMSL light child; native speed + air brake |
| `MER_SLR_05` | 226 | 1 | `0:40` | 0.0051 | 0.0000 | Pure speed-gated air brake |
| `SSC_UltimateAero_10` | 225 | 2 | `0:40` | 0.0000 | 0.0000 | `body_ventL/R` pure air brake; CHMSL light child |
| `LEX_LFA_10` | 182 | 4 | `1:240` | 0.2284 | 0.0000 | Trackless host; XML 2.0 s |
| `POR_CarreraGT_03` | 182 | 1 | `1:120` | 0.0000 | 0.0000 | Trackless host; XML 1.0 s |
| `AST_One77_10` | 232 | 1 | `1:120` | 0.1573 | 0.0000 | Trackless host; XML 1.0 s |
| `AUD_TT_07` | 227 | 5 | `1:240` | 0.1018 | 0.0001 | Trackless host; XML 2.0 s |
| `LAM_LP7004_12` | 214 | 3 | `1:120` | 0.3254 | 0.0000 | Trackless host; XML 1.0 s (`EngineVent` left untouched) |
| `VW_Corrado_95` | 274 | 1 | `1:240` | 0.1735 | 0.0000 | Trackless host with CHMSL light child; XML 2.0 s |
| `MIN_CoupeJCW_12` | 275 | 6 | `1:120` | 0.2216 | 0.0001 | Trackless host with CHMSL light child; `arm1` LookAt flip |

Five matched `RearWing` cars remain outside this path due to donor
hierarchy limits:

* `MCL_F1_93` (host `224`): donor air-brake flap uses `role=0` (`rec[3]`)
  rather than `role=124`.
* `VW_Beetle_04` (`258`), `VW_IECorrado_95` (`171`), `AUD_RS5_11` (`119`):
  host has no `role=124` spoiler record.
* `POR_Panamera_10` (`206`): 8 moving wing meshes on a host with
  `max_slot=24` (`24 + 8 = 32`) exceeds DSF's 32-transform shader limit.

## `POR_997Turbo_07` stationary base under the moving posts (confirmed-static)

Inspecting `por_997turbo_07.carbin` across LODs 1–4 around the bottom
2 cm of `winga`'s two hydraulic posts (`|x| in [0.338, 0.670]`,
`y in [0.677, 0.699]`, `z in [1.849, 2.027]`):

* The only carbin section contacting `winga`'s post bottoms is Forza's
  `trunk` section (`min_dist = 12.32 mm`; 838/1,614 triangles at LOD 1,
  456/680 at LOD 2, 292/408 at LOD 3, 154/234 at LOD 4 sit beneath the
  wing footprint). No other section (`body`, `bumperRa`, lamps) lies
  within 15 mm of the post bottoms.
* On the Porsche 997 Turbo, the fixed lower wing shroud is molded into
  the rear engine decklid (`trunk`), which `damage` assigns 100% to host
  240's boot (`(19, 21)`, role 5) at every LOD (1,614/548/362/52
  triangles at LODs 1/3/4/5).
* Host 240 (RUF CTR3) places its boot (role 5) and spoiler (role 124) as
  siblings under the chassis (role 38), because the mid-engine CTR3's
  engine cover sits ahead of its chassis-mounted spoiler base. When
  `removeAllPanels` removes role 5 on the 997, the entire `trunk`
  decklid—including the fixed base under the posts—leaves with the boot,
  while the chassis-mounted role-124 `winga` remains attached and
  animatable (matching vanilla 240's retention behavior). Because the
  stationary base is genuinely part of `trunk`, there is no missing
  chassis section to rebind.

## Serialized output and offline audit

To check the actual serialized parts after building, pass one or more
batch directories to the audit. It reconstructs all tracks (speed, air
brake, or staged) from the stock ZIP and vanilla archive, verifies every
bound record's hinge, pivot, and 3D rotation pose via the `00514150`
Rodrigues matrix, and checks all three s9 corners per indexed triangle on
merged, individual and chase parts against the source counts:

```powershell
uv run python -m tools.re.active_aero out/after
```

## Headless playback (confirmed-runtime)

Previous #837 verification (`vm1-20261220-201148`, `vm1-20261220-201456`,
`vm1-20261220-202208`, `vm1-20261220-203043`) confirmed `POR_997Turbo_07`,
`POR_BoxsterS_10`, and `MER_SL65AMG_09` stow/deploy/stow cycles and
post-removal retention.

Paired builds at `e03ea49f` (`out/before`) and `37bef61f` (`out/after`)
covering 8 active-aero cars and 2 fixed-wing controls (`RUF_Rt12R_11`,
`FER_F40_87`) passed `upvh lint` on all 10 cars, `tools.re.active_aero`
on all 8 active-aero cars (`max_tick_mm <= 0.2284 mm`,
`max_deployed_mm <= 0.0682 mm`), byte-identity on both fixed controls
(`RUF_Rt12R_11`, `FER_F40_87`), and `render_compare diff`
(`out/rc/active-aero-823`: 8 changed with `0 drawn differently, 8 alike`;
2 unchanged).

Two paired headless VM series verified runtime playback with zero crashes:

* **Speed hysteresis (`0 / 57 / 62 / 57 / 52 mph`)** —
  `vm1-20261221-093530` (`before`) vs `vm1-20261221-094016` (`after`) on
  IDs `1,2,3,4,5,7`:
  * `BEN_Continental_04` (279, 4 panels), `MER_SLSAMG_11` (226, 4 panels,
    `arm3` LookAt flip), `BUG_Veyron_09` (279, 4 panels), and trackless
    `LEX_LFA_10` (182, 4 panels): flush across all speeds in `before`; in
    `after`, flush at `0` and `57 mph`, cleanly deployed with all support
    arms attached at `62 mph`, held deployed at `57 mph`, and cleanly
    stowed flush at `52 mph`.
  * `AUD_R8_08` (139, 5 panels, `arm3` LookAt flip): `before` raised only
    the blade on host 139's donor track leaving an empty gap underneath;
    `after` deploys to Forza's exact height with all arms attached and
    stows flush at `52 mph`.
  * `MCL_MP412C_11` (225, 3 panels, CHMSL light child): `after` cleanly
    raises the wing and both telescoping struts at `62 mph`, holds at
    `57 mph`, and returns to its rest pedestals at `52 mph`.
* **Air-brake playback (`panel_playback.lua`, 20 m/s vs 30 m/s braking)** —
  `vm1-20261221-094821` (`before`) vs `vm1-20261221-095155` (`after`) on
  IDs `4,5,6`:
  * `BUG_Veyron_09` (279, added `kind 0` on speed-only host): flush in
    all phases in `before`; in `after`, flush at `20 m/s` braking
    (`d2brake`), raised to speed pose at `30 m/s` idle (`n0idle`),
    pitched steeply into air-brake at `30 m/s` braking (`n2brake`), and
    returned to speed pose on brake release (`n5idle`).
  * `MCL_MP412C_11` (225, staged `kind 1` + `kind 0`): in `after`,
    telescoping struts stay planted in their sockets through both speed
    (`n0idle`) and steep air-brake (`n2brake`) with the CHMSL brake bar
    lit on the moving wing, returning to speed pose in `n5idle`.
  * `SSC_UltimateAero_10` (225, pure `kind 0`): flush in all phases in
    `before`; in `after`, flush during `20 m/s` braking (`d2brake`) and
    `30 m/s` idle (`n0idle`), both `body_ventL`/`body_ventR` flaps pop up
    under `30 m/s` braking (`n2brake`), and both retract flush on brake
    release (`n5idle`).

## Shared panel-binding notes (pop-up headlamps, #122)

`independent.PanelGroup` and `independent.allocate` generalize the multi-part
bodyless-child path to support `owner_role=37` (front structure,
`reuse_owner=False`, `kind=0x4C48`) alongside `owner_role=124` (active wings,
`kind in {0, 1}`). New hinges are appended after existing host hinges with
`Tree.encode(preserve_indices=True)`, keeping all existing hinge indices
(gauges, hubs, doors, spoilers) unchanged. See `research/lights.md`,
"Production pop-up / hidden headlamp animation".
