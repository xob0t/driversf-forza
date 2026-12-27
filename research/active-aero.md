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

Five matched `RearWing` cars were previously outside the single-124 path due to donor
hierarchy limits (`MCL_F1_93` on `224`, `VW_Beetle_04` on `258`, `VW_IECorrado_95`
on `171`, `AUD_RS5_11` on `119`, and `POR_Panamera_10` on `206`). All five are now
covered by the host-owner and slot-reclamation extensions below.

## Native non-124 owners, no-124 structural hosts, and Option B slot reclamation (confirmed-static)

### 150-host vanilla UPVH survey

Scanning all 150 vanilla vehicles in `out/vanilla/Install/dngvehicles.sp` (`kind == 0`
full `NONR/UPVH` + `NONR/MODL`):

| Category | Hosts | Details |
| --- | ---: | --- |
| Unique `role=124` spoiler | 47 | `43` allocate directly on `role=124` (`94/94` 1-part & 2-part byte-identical); `4` hosts (`163, 244, 265` under rear bumper `role=36`; `181` under `role=0`) are trackless and fall back to structural `role=5`/`38` owners via `is_spoiler_parent` |
| Multiple `role=124` spoilers | 1 | Host `217` (two `role=124` records) — rejected cleanly as ambiguous |
| No `role=124`, unique native non-124 aero record | 1 | Host `224` `rec[3]` (`role=0`, `anim=[0]`, `slot=1`, `model=1`, `hinge=0`, `body=1`, `vmask=0xFFFF`, parent `role=38`, `0` children, native `40`-tick timing `0.33333334 s` preserved) |
| No `role=124`, trackless hosts | 101 | `100/101` allocate cleanly under structural owners (`74` boot `role=5` + `26` chassis `role=38` fallback under trunk-contact; `100/101` under chassis-contact); only fire truck `186` (`max_vis=31`, no `role=5`) is rejected on the 32-bit visible model limit |

Across all 150 vanilla hosts, the secondary native-owner predicate (applied only when
`len(r124) == 0`: unique `type=1` record with non-empty bound `anim` descriptors all in
`kind in (0, 1)`, `slot > 0`, `body >= 0`, `collision >= 0`, `hinge >= 0`, `lod_link < 0`,
`vmask == 0xFFFF`, parent `role in (5, 38)`, and only `type=17` children) uniquely selects
host `224` `rec[3]` (filtering out `160` `kind=3` bodyless scoop, `202` `kind=3`, `289`
`kind=2` tow ramp, and `188/287/302` `kind=4` rotating beacons).

### No-124 structural owners (`role=5` boot vs `role=38` chassis) and `Driver.exe` `008A456B`

Static disassembly of `Driver.exe` PC 1.04 (`008759B0..00875A40`, `0089D8B0..0089D920`,
`008E5F40..008E5F85`, `008A3D6E..008A3F27`, `008A43C0..008A4648`) establishes how panel
detachment interacts with bodyless (`body == -1`) hinged children:

1. On panel detachment (`state == 4`), `0089D8F0 -> 008E5F40(vehicle+0x1300, model, 4)`
   clears bit `model` in the 64-bit visibility mask copied into snapshot `+0xA0..+0xA4`.
   `008759F0..00875A21` skips every record with `body == -1` (`cmp ax, -1; je 0x875a21`),
   so a bodyless child with its own distinct `model` bit never has its bit cleared when its
   parent detaches.
2. In the active transform-stack loop (`008A43F6..008A4500`, `[ebp+0x18c] == 0`), a detached
   `role=5` boot's `008A3D6E` check zeroes `g_PanelTransforms[boot.slot]` (`0049A440`) and
   pushes that zero matrix onto the transform stack (`008A44D7`), collapsing descendants.
   **However**, in the no-stack fast loop (`008A450D..008A4648`, `[ebp+0x18c] != 0`),
   `008A456B..008A4597` tests **only** `bit(record.model)` in `[ebp+0xA0..+0xA4]` and leaves
   `g_PanelTransforms[slot]` at `M_world` if set — which would leave a detached-boot child
   with an independent model bit floating in mid-air.
3. Mounting boot-contacting wings under `owner_role=5` (`reuse_owner=False`) and inserting
   their bodyless hinged children immediately after any leading `type=17` light children of
   `role=5` (before any pre-existing `type=1` child, e.g. host `203`) lets all wing children
   **share `boot.model`** contiguously in preorder. Consequently:
   - `008E5F40` clearing `bit(boot.model)` on `state == 4` hides the wing in **both**
     `008A3D6E` and `008A456B` (zero floating wing in every render path);
   - opening/swinging the boot pushes `boot`'s hinge transform onto the stack (`008A44D7`),
     so the wing tilts up with the boot;
   - `s12 = rest` on `_bodyless_child` keeps crush displacement zero while consuming `0`
     extra `< 32` visible model bits;
   - leaving `role=5` out of `reserved_owners` keeps stationary `trunk` geometry on `role=5`.
4. Mounting body-contacting wings (or hosts lacking a unique un-animated `role=5` boot under
   `role=38`, i.e. 22 bootless hosts, 3 multi-boot hosts `230/271/280`, `290` with a `role=0`
   boot parent, and `289` with a `kind=2` animated boot ramp) under `owner_role=38`
   (`reuse_owner=False`) appends children at the end of `role=38.children`, sharing `1` new
   visible model index (`< 32`). Chassis `(0, 0)` never detaches, so `008A456B` never
   desyncs.
5. Parent choice (`role=5` vs `role=38`) is derived purely from Forza's carbin geometry via
   `MOUNT_TOUCH = 0.02 m` vertex contact against `trunk` vs `body` (`(hits, -min_dist)`),
   selecting `role=5` only when `trunk` has strictly stronger within-2 cm contact and the
   donor has a valid unique `role=5` boot, falling back to `role=38` otherwise.

### Option B slot reclamation for multi-part `role=124` assemblies (`POR_Panamera_10` on host `206`)

Static disassembly of `008A43F6..008A4500`, `008A3E5E..008A3EC5`, and `0040A5D0`/`00408F70`
confirms that when a hinged `role=124` record (`hinge >= 0`) has hinged bodyless children,
`008A44CC..008A44E0` pushes `&g_PanelTransforms[owner.slot]` onto the transform stack, and
`008A3EB5` multiplies each child's local hinge matrix on the left in row-vector convention
(`M_local_row @ M_parent_row`), which in column-vector coordinates is exact nested composition
`M_child_world = M_parent_world @ M_rel`. `upvh.tree_fields` computes the exact nested
`+0x16`/`+0x18` hinge pop counts automatically (e.g. `pops = 3` at the last child on host
`206`, where `role=5` boot -> `role=124` spoiler -> 7 wing children are all hinged).

When `owner_role == 124`, `len(pivots) > 1`, and `max_slot + len(pivots) == 32` (overflowing
DSF's 32-transform shader limit by 1, e.g. `POR_Panamera_10` 8 meshes on host `206` with
`max_slot=24`), `active_aero.groups` looks for a unique drawn wing mesh whose GR2 bone path
(`path[:-1]`) is a strict prefix of every other drawn wing mesh's bone path (true on
`POR_Panamera_10`, where `bone_winga_LOD0` is the ancestor of all 7 other meshes):

* The root mesh binds directly to the `role=124` owner (`reuse_owner=True`, reclaiming
  `slot=22` and adding 1 hinge), sampled with its absolute pose `M_parent(t_i)`.
* The remaining `N - 1` (`7`) descendants emit as bodyless hinged children (`reuse_owner=False`)
  under `role=124`, sharing `role=124`'s visible model index (`27`, keeping `max_vis = 31 < 32`),
  with exact per-tick relative transforms `M_rel(t_i) = M_parent(t_i)^-1 @ M_child(t_i)`
  (rigid inverse `[R^T, -R^T t; 0, 1]`).
* Total slots drop from `24 + 8 = 32` (rejected) to `24 + 7 = 31 < 32` (`0..31`), hinges
  `20 + 8 = 28 <= 32`, and `max_vis = 31 < 32`. Non-hierarchical 8-part assemblies (no unique
  bone-path ancestor) do not reclaim and reject cleanly on the 32-slot limit. Existing
  single-124 multi-part hosts with `max_slot + N < 32` stay untouched (byte-identical).

### Offline verification (all 150 real vanilla hosts)

* **Host `224` (`MCL_F1_93` air brake):** uniquely resolves `rec[3]` (`(1, 1)`), preserves
  native `40`-tick timing, `modl` unchanged, `upvh.lint_vehicle` `0` non-glass problems.
* **Hosts `119`, `171`, `258` (and all 101 trackless no-124 hosts):** `100/101` allocate
  cleanly (`74` under `role=5` including `119, 171, 258, 203`; `26` fallback to `role=38`;
  only fire truck `186` with `max_vis=31` rejects cleanly); `upvh.lint_vehicle` `0` non-glass
  problems on `119`, `171`, `258`.
* **Host `206` (`POR_Panamera_10` 8-part hierarchical wing):** allocates in `31 < 32` slots
  (`0..31`), `max_vis = 31 < 32`, `hinges = 28 <= 32`, `upvh.lint_vehicle` `0` non-glass
  problems; exact world-space composition `D_parent(t_i) @ D_rel(t_i) == D_child(t_i)` across
  all `121` ticks × `7` children has max matrix error `3.745e-8` (`0.000020 mm`; deployed
  `t = 1.0` `2.284e-8`, `0.000012 mm`).
* **Single-124 byte-identity:** `94/94` cases (`47` single-124 hosts × 1-part & 2-part)
  are SHA-256 byte-identical (`UPVH` + `MODL`) to `origin/master`.
* **Deferred:** In-game VM playback on `MCL_F1_93`, `AUD_RS5_11`, `VW_IECorrado_95`,
  `VW_Beetle_04`, and `POR_Panamera_10` awaits a host with FM4/FH1 ISOs; FH4 active wings
  follow in PR 2 of #823.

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

## FH4 stock active rear wings and air brakes (confirmed-static & confirmed-runtime)

### GSF state-machine extraction (`fh4_gsf.read_aero_stages`, confirmed-static)

Unlike FM4/FH1 (`CarAnimationEvents.xml` + `CarAttribs.xml`), FH4 stores its
in-race active-aero controller inside each car's Granny State Machine
(`animations/*.gsf`, both LE32 and LE64 variants; 1-section headers such as
`DON_D8GTO_13` and `NUL_Car_00` return `()`). `fh4_gsf.read_aero_stages`
reuses `_Graph` and walks `LODSelect/InRace_Focus` to its unique `ActiveAero`
(or `active aero`) child `state_machine`, ignoring sibling `vent` and
`frontActiveAero` state machines:

* Parses `containerToken.ChildTokens`, `nodeToken.Transitions`,
  `tr_onconditional` / `tr_onloop`, `scalar_compare` (`0:<, 1:>, 2:<=, 3:>=`,
  with transition-level negation `op ^ 3`), `anim_source`, and `blend_graph`.
* Rejects `linear_remap` steering/lateral-G sliders (`PAG_Huayra_12`,
  `PAG_HuayraBC_16`, `ZEN_TSRS_19`, `LOT_EspritBond_77`), non-speed/brake
  parameters (`throttleinput`, `weather`, `enginestart`), and speed-window
  retractors (`highSpeed -> wing_close`, matching FM4/FH1's `FER_Enzo_02`
  rule). Non-retracting top-speed trim states (`highSpeed_open` on
  `POR_918Spyder_14`, `BUG_Chiron_17`, `BUG_VeyronSS_11`) stay outside DSF's
  single speed bit (`+C50`), matching FM4/FH1's `DownforceThree` treatment.
* **Reversible speed (`kind 1`) + optional staged air brake (`kind 0`)**: from
  the `StartState` rest node, requires a unique speed-open transition to a
  deployed wing clip (following a single `tr_onloop` into its hold state when
  present) with a unique speed-close return transition, plus an optional
  `speed & brake` transition from the deployed state to a distinct air-brake
  clip with a brake-release return.
* **Pure speed-gated air brake (`kind 0` only)**: when no speed-open stage
  leaves `StartState`, matches a unique `speed & brake` transition from rest to
  a wing air-brake clip with a brake-release return (covering pure air brakes
  such as `MCL_Wellington_18`, `BUG_Divo_19`, `LEG_Senna_19`, `ATS_GT_18`,
  `RAE_Tachyon_19`, as well as `MCL_P1_13` / `MCL_P1Owen_13`'s `rest_pose ->
  wing_airBrake` 0.333 s stage while ignoring their `> 135 mph` DRS state).

### Multi-level skeleton chains, exterior routing, and rake pitch (`fh4_aero.py`, confirmed-static)

`fh4_aero.prepare` reads `scene/*_skeleton.gr2` via `fh4_skeleton.read_skeleton`
and loads only the selected stage `.gr2` clips via `fh4.ClipData` +
`forza_gr2._curve`. For each affected bone `b` (all moving bones plus their
skeleton descendants, verifying constant unit scale along every ancestor chain
and rejecting front-only assemblies where every moving bone origin lies at
Forza `z < 0`, such as `ALF_Giulia_16`, `ALF_Giulia_16_FE`, `TOY_SupraRZ_98`):

* **Multi-level bone composition**: composes full ancestor chains from
  `scene/*_skeleton.gr2` (covering 2–4 level parent-child linkages such as
  `BUG_Chiron_17`, `BUG_VeyronSS_11`, `POR_Panamera_17`, `MER_AMGGT_15`):
  `M_forza(b, t) = B @ W(b, t) @ I_b @ B^-1` with `B = diag(1, 1, -1, 1)`.
* **Exterior-only rigid routing (`section_for_bone`)**: in exterior `lods` only
  (never `driver` cockpit routing), non-skinned meshes
  (`skinning_elements_count == 0`) whose `modelbin` bone matches an affected
  skeleton bone's name and bind origin route to `wing_fh4_<bone>`. Flexible
  skinned ailerons (`MCL_Speedtail_19`, `skinning_elements_count > 0`) are
  cleanly skipped. Embedded `SecondaryLights` CHMSL meshes bound to a moving
  wing bone route onto the same `wing_fh4_<bone>` section, so
  `generated_lights.py` automatically parents their `type=17` light leaves onto
  that moving wing record (9 FH4 cars).
* **Rake-pitch conjugation and owner selection (`fh4_aero.groups`)**: reuses
  `active_aero._wing_owner` (native `124`/`224`, structural `role=5` boot vs
  `role=38` chassis via exact 2 cm spatial-hash `_contact_score`, and Option B
  slot reclamation when `max_slot + N == 32`). Conjugates each bind-to-pose
  transform by the FH4 rake pitch `M_pitched = P_rake @ M_forza @ P_rake^-1`
  and rotates the hinge pivot by `P_rake`, then samples via
  `active_aero._rotvec` + `_align_rotvec` (handling LookAt flips on
  `AUD_RS7_13` and `POR_992_19`).
* **Exact 2 cm spatial hash (`active_aero._contact_score`)**: replaces the
  `O(N * M)` brute-force broadcast with an exact `2 cm` 3D voxel hash
  (`dict[tuple[int, int, int], np.ndarray]`), preserving bit-for-bit identical
  contact scores across all 29 FM4/FH1 active-aero sources (`0` mismatches)
  while eliminating the ~60 s stall on high-poly FH4 cars such as
  `LEG_Senna_19`.

### 761-car FH4 offline survey (`out/fh4-aero-survey.json`)

Running `fh4_aero.prepare`, `fh4_aero.groups`, `independent.allocate`, and
`upvh.lint_vehicle` across all 761 FH4 archives enables **45 active-aero cars**
(`111` moving panels across `134` tracks; `MCL_Speedtail_19` prepares a GSF
stage but emits `0` rigid groups because its carbon ailerons are skinned):

* **Stage breakdown**: `7` staged speed + air brake (`kind 1` + `kind 0`:
  `BUG_Chiron_17`, `BUG_VeyronSS_11`, `fer_fxxk_16`, `FOR_Phoenix_16`,
  `FOR_PhoenixWP_16`, `MCL_720Spider_19`, `POR_Cayenne_18`), `29` pure speed
  (`kind 1`), `9` pure speed-gated air brake (`kind 0`: `ATS_GT_18`,
  `BUG_Divo_19`, `LEG_Senna_19`, `MCL_P1_13`, `MCL_P1Owen_13`,
  `MCL_Wellington_18`, `MCL_WellingtonAE3_18`, `MCL_WellingtonSE3_18`,
  `RAE_Tachyon_19`).
* **Owner roles**: `17` native `role=124`, `20` chassis `role=38`, `8` boot
  `role=5`; `9` cars carry moving `type=17` CHMSL light children on the wing
  (`FOR_Phoenix_16`, `FOR_PhoenixWP_16`, `LAM_Urus_12`, `MCL_720S_18`,
  `MCL_720S_RETAIL_18`, `MCL_720Spider_19`, `POR_918Spyder_14`,
  `POR_CarreraGT_03`, `RIM_Concept2_19`).
* **Precision & lint**: max orthogonality error `max |R^T R - I| = 1.03e-5`
  (`AUD_RS7_13`, well below `1e-4`); worst per-tick and deployed vertex error
  `0.000333 mm` (`0.33 um`, `AUD_RS7_13`); `0` non-glass `upvh.lint_vehicle`
  errors across all `45/45` enabled cars; `0` regressions across all `29`
  FM4/FH1 active-aero sources.

### Paired FH4 build and headless VM playback (confirmed-runtime)

Paired 6-car FH4 fleet builds at `5843223c` (`out/before-aero`) and
`bd118d98` (`out/after-aero`) covering `BUG_Chiron_17` (host 196, `role=124`,
staged `1+0`, 3 panels), `FOR_Phoenix_16` (host 228, `role=124`, staged `1+0` +
CHMSL, 3 panels), `MCL_720S_18` (host 147, `role=38`, speed `1` + CHMSL, 5
panels), `POR_918Spyder_14` (host 148, `role=5` boot, speed `1` + CHMSL, 4
panels), `MCL_Wellington_18` (host 147, `role=38`, pure air-brake `0`, 2
panels), and fixed-wing control `aud_r8v10plus_16`:

* All `6/6` packages and all `6/6` merged archive IDs pass `port_car.run_lint`
  with `0 problem(s)`.
* Fixed-wing control `aud_r8v10plus_16` is SHA-256 byte-identical (`car.sp`
  and VEHC visual digest unchanged).
* All `5/5` active-aero cars match their `before` exterior scenes triangle-for-triangle
  at rest (`only_before = 0, only_after = 0` across all `1,478,938` exterior
  triangles: `BUG_Chiron_17` `280,216`, `FOR_Phoenix_16` `328,160`,
  `MCL_720S_18` `281,221`, `POR_918Spyder_14` `236,249`, `MCL_Wellington_18`
  `353,092`).
* Headless VM playback (`vm2-20261226-095720`, `panel_playback.lua`, IDs
  `1..5`, `crashed=False`) verified all 5 active-aero cars in-game:
  * `BUG_Chiron_17` (ID 1): flush at `20 m/s` braking (`d2brake`), raised on
    both telescoping pistons at `30 m/s` idle (`n0idle`), pitched steeply into
    air-brake at `30 m/s` braking (`n2brake`), and returned to speed pose on
    brake release (`n5idle`).
  * `FOR_Phoenix_16` (ID 2): flush in `d2brake`, raised in `n0idle`, pitched
    into steep air-brake in `n2brake` with its red CHMSL bar lit on the raised
    wing, and returned to speed pose in `n5idle`.
  * `MCL_720S_18` (ID 3, `role=38`, 5 panels) and `POR_918Spyder_14` (ID 4,
    `role=5` boot, 4 panels): flush in `d2brake`, cleanly raised with all
    support arms attached in `n0idle`, holding speed pose with their CHMSL
    bars lit under `30 m/s` braking in `n2brake`.
  * `MCL_Wellington_18` (ID 5, pure `kind 0`): flat cruise trim in `d2brake`
    and `n0idle`, steeply pitched into air-brake in `n2brake`, and returned
    flat in `n5idle`.

### Legacy-host fallback for bumper-parented `role=124` spoilers (confirmed-static)

In the 150-host vanilla survey, four hosts (`163`, `244`, `265` under rear
bumper `role=36`, and `181` under `role=0`) carry a unique trackless
`role=124` record (`hinge == -1`, no `panel_animation` bindings) whose parent
is outside `{5 (boot), 38 (chassis)}`. Previously `active_aero._wing_owner`
accepted any unique `role=124` record as `owner_role=124`, while
`damage/independent._spoiler` rejected non-`{5, 38}` parents with
`unsupported spoiler parent`, atomically dropping the entire active rear-wing
assembly on four `--legacy-host` FH4 cars (`POR_718CaymanGTS_18` and
`POR_992_19` on host `244`; `fer_488gtb_16` and `koe_regera_16` on host
`163`).

* **Shared parent predicate (`damage/independent.is_spoiler_parent`)**: both
  `native_spoiler_record` and `_spoiler` now check the same predicate
  (`parent is not None and parent.type == 1 and parent.role in (5, 38)`),
  eliminating any disagreement between native-owner discovery and allocation.
* **Structural fallback (`active_aero._wing_owner`)**: when a donor has a
  unique trackless `role=124` record under an ineligible parent, `_wing_owner`
  falls back to `_mount_role` (`role=38` chassis or `role=5` boot from Forza
  `MOUNT_TOUCH` contact), leaving the donor's `role=124` intact as a
  stationary damage record under its original parent and emitting bodyless
  hinged children with source-derived track timings (`_ZERO_TAIL`). Duplicate
  `role=124` hosts (e.g. `217`), animated `role=124` records on ineligible
  parents, incompatible native controllers, and skinned/non-rigid geometry
  (`MCL_Speedtail_19`) stay cleanly rejected.
* **Full-roster audit (759 FH4 player cars + 728 FM4/FH1 Xbox cars)**:
  * Legacy FH4 active wings increase from **`41 → 45` cars**
    (**`102 → 111` moving panels**, **`125 → 134` tracks**, `0` failures —
    100% parity with host-free):
    * `POR_718CaymanGTS_18` (host `244`): `role=38` chassis, `1` panel, `1` track (`kind 1`, `120` ticks).
    * `POR_992_19` (host `244`): `role=38` chassis, `5` panels, `5` tracks (`kind 1`, `120` ticks).
    * `fer_488gtb_16` (host `163`): `role=38` chassis, `1` panel, `1` track (`kind 1`, `120` ticks).
    * `koe_regera_16` (host `163`): `role=5` boot, `2` panels sharing boot model, `2` tracks (`kind 1`, `120` ticks).
  * All `41` previously working legacy FH4 active-aero cars, all `45/45`
    host-free FH4 cars, and all `26/26` FM4/FH1 Xbox active-aero cars
    (legacy + host-free, `81` panels, `93` tracks) show **`0` diffs**
    (SHA-256 byte-identical `UPVH` + `MODL`).
* **Paired 6-car `--legacy-host` builds (`POR_718CaymanGTS_18`, `POR_992_19`,
  `fer_488gtb_16`, `koe_regera_16`, plus controls `POR_911TurboS_14` and
  `aud_r8v10plus_16`)**:
  * `port_car.run_lint`: `0 problem(s)` on all `12/12` legacy builds.
  * Both controls (`POR_911TurboS_14` on `240` and `aud_r8v10plus_16` on
    `139`) are SHA-256 byte-identical (`car.sp` unchanged).
  * On all `4/4` restored cars, serialized `s9` triangle counts (full +
    exterior, `0` mixed triangles) and decoded hinge tracks match the
    host-free active wing assemblies identically, while each donor's original
    `role=124` record stays un-animated under rear bumper `role=36`.
  * Rest-pose verification confirms `0` changed exterior triangles across
    `921,810` `kind=2` exterior triangles (`POR_718CaymanGTS_18` `224,966`,
    `POR_992_19` `227,211`, `fer_488gtb_16` `226,275`, `koe_regera_16`
    `243,358`) and `0 / 1,800,000` changed pixels per car (`max_abs_u8 = 0`)
    across all 5 standard `car_render` views (`front3q`, `rear3q`, `side`,
    `front`, `rear`).
