# FH4 Front-Door Bone Ownership and 3D Source Hinges

## Root cause of `#1005` / `#1012` door separation (confirmed static)

Offline replay of all **134 FH4 cars** (`258` swinging front-door sides, LODs 1–5; local evidence in `out/incident-1005/` and `out/door-hinge-1012/`) traced every one of the **2,162** pane-to-skin split edges reported under `#1005` to the same structural mismatch:

- `#1005` assigned rigid front-door window panes directly to the swinging UPVH front door (`role 31/32`), while leaving the door's painted skin, opaque window frame, handles, jambs, interior door cards, `Details/speakerdoor*`, and `Hood/mirrorbase*` on DSF's host-surface voting (`nearest`, `smooth_labels`, `part_relabel`, `part_trim`, and `in_door_card`).
- Across those 134 cars (L1–L5), **729,222** direct `boneDoorLF`/`RF` `DoorSection` triangles and **5,775** direct `Details/speakerdoor*` / `Hood/mirrorbase*` triangles missed their front door, while **284,432** rigid `root` triangles (skirts, sills, fenders, quarters) and **26,282** other foreign triangles (`rearDoor`, `elsewhere`, `skinned`, `unknown`) leaked onto the swinging front doors.
- On 134 of the 177 regressed sides, the painted skin already diverged at a finer LOD than the first pane split, and on coarse LODs leaked `root` components became the largest door component in `part_spans`, causing `part_trim` to evict the actual door skin.

## Two-way source bone ownership and scope boundaries

Because FH4's `CarScene` attachments bind rigid door parts directly to `boneDoorLF` / `boneDoorRF` with a single bind transform and a rotating `Animations/door{LF,RF}_open.gr2` clip:

1. **Proving front-door bones (`fh4_doors.door_bindings`)**: Independent of `fh4_glass.door_panes`, prove each side directly from exterior `Doors` meshes (`doorlf`/`doorrf`) rigidly bound (zero skinning, single bind matrix) to `boneDoorLF`/`RF` with a rotating `door{side}_open.gr2` clip. This also covers cars without ordinary `door_panes` (`INT_LoadstarHW_69`, `FOR_Bronco_75`, `FER_F50_95`).
2. **Direct tagging (`fh4_doors.door_origin`)**: Tag any direct rigid companion on a proved `boneDoorLF`/`RF` bone (including `Doors`, `Windows`, `InteriorWindows`, `Details/speakerdoor*`, and `Hood/mirrorbase*`), while keeping child bones (`boneMirror*`, `boneGlass*`) and skinned/mismatched draws untagged.
3. **Two-way ownership on active swinging front doors (`DamagePlan.assignment`)**:
   - Preserve the finest-LOD `self.swinging` decision so held doors (e.g. `PEE_P50_62`) stay held.
   - On `body` (`nearest`), assign proved `DoorSection` subsections directly to their swinging front door and exclude active front-door pairs from `allowed` for all foreign subsections (`0` foreign tris on front doors, `0` `part_spans` hijacks).
   - On `interior`, bypass geometric `in_door_card` for proved swinging front doors and assign `interior` `DoorSection` draws directly to their swinging front door. Across the 134 cars (L1–L5), updating `in_door_card`'s geometric slab with two-way body spans tripled false `root` interior grabs (`148,427 -> 441,211`), whereas direct bone ownership achieves `671,490 / 671,490` door-card triangles hit with `0` missed and `0` false grabs. Rear-door `in_door_card` remains untouched.
   - On `majority` glass sections (`glassLF`/`glassRF`), assign proved `DoorSection` subsections (both `window` panes and opaque `black_glass`/`dsf_trim_art` frames) directly to their swinging front door, while retaining the clean two-way door `span` so child-bone panes (e.g. `PAG_Huayra_12`'s `boneGlassLF`) still attach via `within_span`.
   - **Scope boundary (`mirrorL`/`mirrorR`)**: Leave `section_rule == "side"` (`mirrorL`/`mirrorR`, UPVH roles `40`/`41`) strictly untouched. Across 134 cars, `13,361` triangles of `Doors/wingmirrorl|r` bind directly to `boneDoorLF`/`RF`; pulling them onto roles `31`/`32` emptied roles `40`/`41` on 126 car-LOD entries and distorted door boxes. Keeping them on roles `40`/`41` lets `_remount_mirrors` hang them under the door record as independently detachable mirrors.

## 759-car kinematics and 290-door vanilla UPVH convention (confirmed static)

Host-box hinge fitting (`hb.to(fb, old)` + `MAX_HINGE_MOVE = 0.35 m`) regressed 110 of 258 sides under two-way ownership (e.g. `AH_3000_65` 770 mm, `INT_LoadstarHW_69` 1,821 mm, `FOR_Coupe_32` 945 mm, `MCL_Wellington_18` 961 mm) because host and Forza doors differ in shape and hinge placement.

Inspection of all **290 vanilla DSF front doors** in `dngvehicles.sp` confirms:
- `290 / 290` store `piv.w = 1.0`, `ax.w = 0.0`, `limit = 0.0`, `param = 0.0`.
- DSF natively uses arbitrary 3D right-handed unit hinge axes at `hinge + 0x10`: conventional `(0, ∓1, 0)`, Aston DB9 tilted `(0.174, ∓0.985, 0)`, DeLorean gullwing `(0, 0, ±1)`, Lamborghini scissor `(1, ±0.26, ±0.08)`, McLaren F1 / MP4-12C / SLR butterfly `(0.50, ∓0.41, ±0.76)`, and Tour Bus rear-hinged RF `(0, -1, 0)`.

Sampling all **759 FH4 stock cars / 1,518 sides** (`out/door-hinge-1012/kinematics_759.csv`) across 17 poses (`t = 0 .. duration`) from `scene/*_skeleton.gr2` + `Animations/door{LF,RF}_open.gr2` reveals exact empty physical chasms separating pure single-axis hinges from compound/multi-axis mechanisms:

| Gate | Passing sides | Empty chasm | Excluded sides |
| --- | ---: | --- | ---: |
| Skeleton bone present | 1,422 | — | 96 (`no_skeleton_bone`, open-cockpit / single-door) |
| Clip decodes on `boneDoor{side}` | 1,419 | — | 3 (`FOR_Transit_65` LF/RF, `RAE_Tachyon_19` LF — GR2 curve 10; `QDA_VTech_77` decodes cleanly via `fh4.motion`) |
| No animated ancestor bone in clip | 1,413 | — | 6 (`KOE_Agera_11`, `KOE_AgeraRS_17`, `koe_one_15` — `hinge_doorarmLF/R`) |
| Opening angle `>= 1.0°` | 1,411 | `[0.0°, 37.3°)` | 2 (`VW_94_IDR_18` 0.0° / 102.3 m pure translation) |
| Origin translation `< 1.0 mm` | 1,324 | `(0.00, 1.24) mm` | 87 (`>= 1.24 mm`, incl. `BUG_EB110SS_92` 30.8 mm, `MER_SLSAMG_11` 27.0 mm, `QUA_Regalia*` 131.3 mm) |
| Axis drift `< 0.5°` across 17 poses | 1,373 | `(0.030°, 0.737°)` | 38 (`>= 0.737°`, incl. `MCL_600LT`/`650S`/`720Spider`/`MP412C` 17.5°–19.4°) |
| **All pure 1-DOF gates combined** | **1,305 sides (658 cars)** | — | Remaining swinging doors keep two-way ownership and fall back to host-box hinge |

For every side passing all gates:
- Art-space fixed point at `t = 0`: `p0_art = (H @ G(0))[:3, 3]` (using `G(0)` rather than `b.local` eliminates the 0.46–0.76 mm bind-vs-clip offset on `FOR_RacingPuma_99` and `FOR_RangerRaptor_19`).
- Relative rotation in Forza model space: `R_forza(t) = (B @ H @ G(t) @ inv(G(0)) @ inv(H) @ inv(B))[:3, :3]`, giving Forza-space `DoorHinge(pivot = B[:3,:3] @ p0_art, axis = unit_axis(R_forza))`.
- **Rake pitch integration (`#1038`)**: `_apply_rake_pitch` rigidly pitches `DoorHinge.pivot` (`_pitch_point`) and `DoorHinge.axis` (`_pitch_vector`) alongside the body geometry.
- **DSF placement (`DamagePlan.patch_upvh`)**: `place.point(hinge.pivot)` writes `+0x00` and `D @ hinge.axis = (-ax, ay, -az)` (`det(D) = +1`) writes `+0x10`, preserving `w = 0, limit = 0, param = 0`. Across all pure-rotation doors in the 134+3 car set (`262 / 264` sides; only `BUG_EB110SS_92` LF/RF translates 30.8 mm), hinge motion RMS drops to **0.00 mm** across L3/L4/L5.
- `COLLISION_SCALE = (0.67, 1.5)` is left unchanged; median PDL outside area improves from `4.1% -> 1.9%` at L3 and `1.9% -> 0.0%` at L5.
