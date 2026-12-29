# FH4 exterior backing — disconnected fender screens (confirmed static, #966)

## Problem

On `BMW_2002Turbo_73`, the upper front nose aperture sits behind
`BumperF/grille_a` (plastic slats and chrome kidney surround, bound to `root`
and routed to `bumperFa` / UPVH role 35) and above the lower radiator
(`grillbackgroun_acradiator_001`, ending at `y = 0.220 m`). In FH4's stock
`Fenders` attachment (`fenders_a.modelbin`), `fenders_a_LOD*` carries a
root-bound, unskinned, opaque (`render_pass == 0x11`), zero-flag
`simplediffuse` `backfacingGeo` black screen (`x = -0.672..+0.672 m`,
`y = 0.314..0.463 m`, `z = -2.026..-1.852 m`, `108/32/28/6` triangles across
LOD1/3/4/5) spanning behind the entire grille.

Because this screen has **zero reversed edges** against any painted or trim
skin in `Fenders`, `_pre_lens_role` drops it and `fh4_backing.collect` had no
contact-based anchor for it:

- **Intact (`kind 2` / `kind 0` mask 4):** orthographic 2 mm front rays hit
  interior seats, centre stack, shifter, and floor `961..2,815 mm` behind the
  open grille slots on `26,556` samples at LOD1 (`26,369` interior + `200`
  empty background at LOD3).
- **Bumper detached (`bumperFa` / role 35 removed):** removing the bumper
  opens a hollow nose void straight through to the cabin and front tyres
  (`37,736` samples at LOD1, `37,976` at LOD3).

## Rule (data-derived, zero fitting)

In `src/dsfforza/convert/fh4_backing.py`:

1. Keep all existing stock `Fenders` draw gates (`kind == "Fenders"`,
   exterior draw group, every selected mesh unskinned and bound to `root`,
   unmerged `fenders_a_LOD*`, `render_pass == 0x11`, exact unsuffixed
   `backfacingGeo`, `backing_flags == 0`, `simplediffuse`, resolved type-1
   CBMP diffuse colour).
2. Partition the draw's index components (`_pieces`) into edge-connected seam
   groups (`part_components` along shared boundary edges).
3. Select a group (`_free_fender_screens`) only when all five invariants hold:
   - **Zero skin contacts:** no boundary edge has a reversed edge on any
     non-`backfacingGeo` mesh in `Fenders` at this LOD (no skin seam to tear
     under panel crush or wing swing).
   - **Clean manifold edges:** every directed edge of the group has source
     count `1` across all selected draws in `Fenders`, and reverse count `0`
     on outer free edges or `1` on internal edges and paired internal seams
     (vetoing duplicate or extra source faces).
   - **Centreline straddling (`lo.x < 0.0 < hi.x`):** a component spanning
     both sides of Forza's `x = 0` midplane cannot belong to a single left
     (`33`) or right (`34`) front wing; in DSF's UPVH hierarchy it belongs to
     the rigid front structure (`FRONT_STRUCTURE = 37`).
   - **Strict shell containment (`lo >= shell_lo` and `hi <= shell_hi`):**
     every vertex lies inside the 3D AABB of the opaque (`0x11`) unmerged
     non-`backfacingGeo` `fenders_a_LOD*` meshes at this LOD. This excludes
     coarse-LOD decimation protrusions outside the fender shell without any
     distance constant or threshold (e.g. `SUN_Tiger_67` L5 `-35.9 mm`,
     `FOR_EscortRSCosworth_92` L5 `-59.9 mm`, `AMC_JavelinAMX_71` L5
     `-1.8 mm`, `FIA_131AbarthStradale_80` L4 `-3.3 mm`).
   - **Zero strict shell triangle intersections (`_intersects_shell`):** no
     triangle in the screen strictly intersects (non-coplanar Möller 1997
     interior piercing or coplanar 2D interior overlap, zero clearance margin)
     any opaque (`0x11`) unmerged non-`backfacingGeo` `fenders_a_LOD*`
     triangle at this LOD. AABB containment alone is insufficient when a
     coarse-LOD decimated screen sits inside the fender bounding box yet
     pierces a recessed grille surround (e.g. `AMC_JavelinAMX_71` LOD3/LOD4
     protruding `2.77 mm` through `chrome_satin`, producing `223`/`238` broken
     black pixels across the intact silver surround at masks 4/8).
4. Emit with `contacts = []` and `required_role = FRONT_STRUCTURE` (`37`).
   In `draw()`, `_resolve_owner` binds contact-less backing only when `roles`
   (the existing drawn rigid panels in `DamagePlan._geometry`) contains
   **uniquely one** panel with `role == required_role` — never creating a new
   panel draw, never falling back to chassis (`38`), and preserving original
   boxes, hinges, collision, UPVH/PDL, shut lines, and cockpit AO unchanged.

### Why `FRONT_STRUCTURE` (37) over `CHASSIS` (38)

In synthetic frontal-only crush (`roles 4, 33, 34, 37` at full `s12`,
`bumperFa` detached, `chassis` role 38 at rest), binding the screen to
`role 37` crushes it backward cleanly inside the deformed nose alongside the
front structure, whereas binding it to `role 38` leaves the flat black screen
protruding ahead of the crumpled headlight pods and front wings.

## Full 759-car stock FH4 replay

Replayed across all **759** stock player FH4 scenes (and all **783** FH4 zip
scenes) at standard output levels (LOD1/3/4/5 -> masks 2/4/8/16):

- **6 changed cars**, **11 groups**, **532 source triangles** total.
- **0** exact cross-attachment edge incidences (same-direction or reversed)
  against any other exterior attachment, and **0** strict triangle
  intersections against any non-`backfacingGeo` mesh in `Fenders`, across all
  11 surviving groups.

| FH4 media | Groups | LOD1 (mask 2) | LOD3 (mask 4) | LOD4 (mask 8) | LOD5 (mask 16) | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `AMC_JavelinAMX_71` | 1 | 24 | 0 | 0 | 0 | 24 |
| `BMW_2002Turbo_73` | 4 | 108 | 32 | 28 | 6 | 174 |
| `FIA_131AbarthStradale_80` | 1 | 0 | 0 | 0 | 12 | 12 |
| `LOT_Cortina_66` | 2 | 286 | 0 | 0 | 0 | 286 |
| `ROV_SD1_84` | 1 | 0 | 0 | 0 | 4 | 4 |
| `TG_TrackTor_18` | 2 | 0 | 16 | 16 | 0 | 32 |

Rejected centreline-straddling candidates:

- **Outside `fenders_a` shell AABB:** `SUN_Tiger_67` L5 (`-35.9 mm`, 2t),
  `FOR_EscortRSCosworth_92` L5 (`-59.9 mm`, 30t), `AMC_JavelinAMX_71` L5
  (`-1.8 mm`, 24t), and `FIA_131AbarthStradale_80` L4 (`-3.3 mm`, 14t).
- **Inside `fenders_a` shell AABB, strictly intersecting opaque `fenders_a`
  shell triangles (8 groups, 302 tris):**
  - `AMC_JavelinAMX_71` L3 (`24t`, `chrome_satin`: 35 pairs) and L4 (`24t`,
    `chrome_satin`: 27, `blkplastic_lgl`: 4)
  - `FIA_X19_75` L3 (`60t`, `Material__25`: 48, `undercarriage`: 9) and L4
    (`56t`, `Material__25`: 42, `undercarriage`: 9)
  - `LOT_Cortina_66` L3 (`20t`, `chrome`: 4)
  - `LOT_ExigeS_12` L1 (`54t`, `blkplastic_lgl`: 134)
  - `TG_TrackTor_18` L1 (`14t`, `carPaint`: 44)
  - `TOY_MR2SC_89` L1 (`50t`, `carpaint`: 8)

All 22 cars with one-sided (`x > 0` or `x < 0`) disconnected pieces remain
excluded (no wing-vs-front-structure ownership proof; several also protrude
through outer fender paint/trim at coarse LODs).

## Paired host-free verification

Paired `--host-free` builds (`dsff fh4 fleet --host-free`) before
(`origin/master`) vs after across candidate cars + 2 unchanged controls
(`ACU_IntegraR_01` and `SUN_Tiger_67`):

| FH4 media | `dsfcar.validate` | `car.sp` | UPVH / `k1` | `k2` (m2) | `k0` (m4 / m8 / m16) | Chunk delta |
| --- | --- | --- | --- | ---: | ---: | ---: |
| `AMC_JavelinAMX_71` | OK | changed | identical / identical | +24 | 0 / 0 / 0 | +4,096 B |
| `BMW_2002Turbo_73` | OK | changed | identical / identical | +108 | +32 / +28 / +6 | +8,192 B |
| `LOT_Cortina_66` | OK | changed | identical / identical | +286 | 0 / 0 / 0 | +16,384 B |
| `FIA_131AbarthStradale_80` | OK | changed | identical / identical | 0 | 0 / 0 / +12 | +0 B |
| `ACU_IntegraR_01` (control) | OK | identical | identical / identical | 0 | 0 / 0 / 0 | +0 B |
| `SUN_Tiger_67` (control) | OK | identical | identical / identical | 0 | 0 / 0 / 0 | +0 B |

All **6** source-level cars (**11 groups, 532 packed triangles**) have a
unique drawn `role 37` panel at every matching LOD under `--host-free`:
`AMC_JavelinAMX_71` (+24/0/0/0), `BMW_2002Turbo_73` (+108/+32/+28/+6),
`FIA_131AbarthStradale_80` (0/0/0/+12), `LOT_Cortina_66` (+286/0/0/0),
`ROV_SD1_84` (0/0/0/+4), and `TG_TrackTor_18` (0/+16/+16/0).

Physical `car_render` checks across intact (`kind 2` clean and `kind 0`
mask 4/8/16), bumper-detached (role 35 omitted), and frontal-crushed
(`roles 4, 33, 34, 37` at full `s12`) views confirm zero poke-through and
zero z-fighting across all changed cars:

- `AMC_JavelinAMX_71`: `k0` masks 4 and 8 are byte-identical (`+0` tris, `0`
  diff pixels front and front-3/4, eliminating the `223`/`238` px silver grille
  surround intersection); `k2` adds `+24` tris behind the grille (`2` px
  front, `4` px front-3/4, closing background/cabin gaps behind the slots).
- `BMW_2002Turbo_73`: closes open-grille cabin see-through when intact
  (`2,150` px front / `423` px front-3/4 at `k2`, `1,730` px front / `383` px
  front-3/4 at `k0` m4), closes the hollow nose when `bumperFa` detaches, and
  crushes cleanly inside the deformed front end on `role 37`.
- `LOT_Cortina_66`: closes painted-through chrome grille recess (`2,922` px
  at `k2`).
- `FIA_131AbarthStradale_80`: closes see-through grille aperture (`3,927` px
  at `k0` m16).
