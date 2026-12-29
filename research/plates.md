# Licence plates

Updated: 2026-12-29

How vanilla DSF cars draw licence plates, what Forza cars carry, and how
`src/dsfforza/convert/plates.py` places plates on converted cars
(`ConvertOptions.plates`, on by default; `port_car.py --no-plates` disables it).
Evidence tags follow `dngvehicles.md`.

## FH4 embedded US plate lights (#958, confirmed static)

DSF supplies the plates. The FH4 importer skips the source `Plate` models.
The same hardware can also appear as individual meshes in `SecondaryLights`.
Select by the exact first mesh token `PlatelightUS` (case insensitive) there
to skip both the lamp and its housing. Keep the other meshes in the model.
The Citroën DS 23 uses a material named `Plate_light` on `taillightL` and
`taillightR` beside the rear plate. Those surfaces stay in the car.

In 783 stock scenes, 158 cars have this mesh family under `Plate`, all
including LOD0. Only CHE_BelAir_57 and CHE_BelAir_Stories_57 embed it in
`SecondaryLights`. Their identical `taillightc_a.modelbin` includes
`Plate_Light` at LOD3–5 and `blkPlastic_SGL` at LOD3–4. The five draws
match the standalone assembly on CHE_ImpalaSS_64, ACU_IntegraR_01 and
MAZ_RX7_97 in mesh and material names, shader, pass, index pattern and
lamp UV0 triangles. Compare the 28 sorted pair distances of the eight
vertices per draw. The largest differences are 0.025 mm for the lamp
and 0.002 mm for its housing. Material blobs differ. No measured distance
enters selection.

The Bel Air lamp's source Mesh BBox spans ±6.95 mm in Z at Y −1.81 mm.
The housing spans ±8.53 mm at Y +1.81 mm. Direct SNORM16 position reads
agree with the decoder. Both use the identity root, as does the rear
chrome in the same file at Z −2.622 to −2.592 m (raw FH4 axes, LOD3).
The actual PlateUS base follows boneTrunk at Z −2.557 to −2.527 m.
Moving the entire model would displace the chrome.

Replaying `selected_meshes` over both views changes 10 of 85,862
SecondaryLights records, all exterior (40 triangles). Check the full
entry masks 4, 8 and 16 for the misplaced type-2 faces near the axle
midpoint. The close exterior already lacked them. See `out/belair-qa`
for the source records and `out/plate-fix/{identity,replay}.log` for
the assembly and selection checks.

## FH4 stock `Plate` CarScene locators and plate-lamp wiring (confirmed-static)

Confirmed-static across all 761 non-traffic FH4 stock scenes (759 player scenes):

- **Coverage (707/761 non-traffic, 706/759 player cars; 709 draws: 707 rear, 2 front):**
  `709/761` non-traffic scenes carry stock `Plate` exterior attachments (`part_type` maps
  `Plate`/`plate`/`Plates`/`plates` -> `"Plate"`, `draw_groups & EXTERIOR`, `1 in
  exterior_lods(mesh.levels_of_detail & md.levels_of_detail)`, `render_pass & 16`,
  `material_id >= 0`, all 1,004 attachment records on `bone_name == "<root>"` with identity
  transforms). Of those:
  - **682 cars (684 draws: 682 rear + 2 front)** use shader `retro_licenseplate_base`
    (`US_Plate_base` 321, `EU_Plate_base` 363);
  - **25 Horizon Edition / special-edition cars** (`*_HE_*`, `MCL_P1Owen_13`) use shader
    `badge_clc_diffusemetallerpch1masknorm` on the identical `US_Plate_base` (6) /
    `EU_Plate_base` (19) 3D slab mesh;
  - The remaining 2 attachments are `HOL_530_MalooFD_16` (custom Formula Drift `Plate`
    material) and `VW_94_IDR_18` (a broken flat horizontal `EU_Plate_Atlas` quad with
    `dy = 0.3 mm`), both excluded.
  - All auxiliary hardware (`platelight*`, `platebracket*`, `platemanu*`,
    `retro_licenseplate_atlas`, `licenseplate_atlas`, `licenseplate_shadow`, `Screw`,
    `Shadow`) is skipped.
- **Zero-leak invariant (`SceneInputs.plate_locators`):** Extracted `PlateLocator` records
  (Forza-space unique vertices, normals, skeleton bone name) are stored strictly on
  `SceneInputs.plate_locators` — never in `car.body`, `cabin`, `sheets`, or `dsf_materials`
  — so `--no-plates` and plateless hosts never draw raw 528–550-tri FH4 plate slabs.
  `fh4._apply_rake_pitch` pitches `plate_locators` with the exact same rigid transform
  (`rot_forza`, `pivot_arr`) applied to `body` and `backing`.
- **End classification (geometry, never filename):** 22 player cars ship their rear plate
  under `fplateeu_a.modelbin` / `fplateus_a.modelbin` (`AST_DBSSuperleggera_19`,
  `AH_3000_65`, etc.), while only 2 non-traffic cars carry a genuine front plate
  (`AST_DB5Bond_64` and `pg_flatbedtruck_stories_19`). `_scene_locator` classifies strictly
  by DSF geometry centroid (`cz > z_mid` front vs `<= z_mid` rear) and requires outward
  front-face normals (`nd < -0.5`), classifying all 22/22 `fplate*` rear cars cleanly.
- **Bimodal US vs EU aspect fitting (`EU_PLATE_ASPECT = 3.0`, derived):** Across all 707
  cars / 709 draws (including 19 US-geometry slabs whose material slot is named
  `EU_Plate_base`), front-face 3D aspect ratio `w / (hy * hypot(1, tilt))` splits cleanly
  into two disjoint clusters with an empty gap from `2.021` to `4.063`:
  - **348 US slabs** (`12 × 6 in`, `~305 × 152 mm`): aspect `1.937..2.021`. Kept at Forza's
    exact `(w, hy)` dimensions (matching FM4/FH1 `numberplate` quads, `1.832..2.109`).
  - **361 EU slabs** (`520 × 110 mm`): aspect `4.063..5.165`. Scaled from `host.size`
    preserving its 3D aspect inside `(w, h_slant)`: `k = min(1.0, w / base_w, h_slant /
    base_h)`, `size = (base_w * k, (base_h * k) / hypot(1, tilt))` (~`0.238 × 0.110 m`
    centred at `(cs, cy)`), avoiding 2.5× horizontal stretch of DSF's San Francisco plate
    while staying strictly inside the EU recess height.
- **Curvature (`bend`), depth snap, and damage panel ownership:** Front-face vertices
  (`nd < -0.5`) recover `tilt` (clamped to `±MAX_TILT`) and convex `bend` over the placed
  DSF width (clamped to `[0, BEND_MAX]`, zeroed when half-plate deflection `< 1 mm`,
  `LOCATOR_FLAT_DEFLECTION`; 558/684 flat slabs measure `<= 0.002`, curved EU slabs reach
  `0.030` on `AST_One77_10` and `0.058` on `TVR_Sagaris_05`). Depth snaps to the LOD-1
  body depth map over the exact plate rectangle (`min(body_rel[backed]) - PROUD`, pulling
  `~9.3 mm` thick US slabs flush onto the panel) and reads `surface` from majority `dm.sec`
  when majority-backed within `OPENING`; unbacked open-frame plates (`AC_Class10_15`) fall
  back to the locator's rear plane (`d_back - PROUD`, clamped against any nearer bar) and
  skeleton-bone section mapping (`*trunk*` -> `trunk`, `*bumperr*` -> `bumperRa`,
  `*bumperf*` -> `bumperFa`, else `body`).
- **Plate-lamp cue wiring (`dsf_trim_art~numplate`):** `fh4.lamp_role` returns
  `"dsf_trim_art~numplate"` when `fh4_lamps.plate_light` matches (`CIT_DS23_75`, etc.),
  keeping `fm.technique_scale(...)[0] == "dsf_trim_art"` (`dsf_materials` rendering
  byte-identical) while exposing `fm.technique_source(...) == "numplate"` to
  `plates.plate_lamps()` and `plates.lamp_aim()`.
- **Verification:**
  - *761-car offline survey:* 707 cars (706 player) / 709 locators (707 rear, 2 front),
    0 errors, 0 invalid locators, 22/22 `fplate*` classified rear. Notable before/after
    fixes: `JAG_IPACE_18` (`recess` on `trunk` `y = +0.365` -> `forza-locator` on `bumperRa`
    `y = +0.216`, `-15.0 cm`), `CHE_BelAir_57` (`pocket` over Chevrolet trunk emblem
    `y = +0.140` -> `forza-locator` on `trunk` recess `y = -0.140`, `-28.0 cm`),
    `MAZ_MX5_16` (`y = -0.331` -> `-0.291`, `+4.0 cm`), `FOR_Coupe_40` (`y = -0.245` ->
    `+0.083`, `+32.8 cm`), `AST_DBSSuperleggera_19` (`trunk` `+0.353` -> `bumperRa`
    `+0.160`), `AST_DB5Bond_64` (front + rear `forza-locator`), `AC_Class10_15` (unbacked
    `body`), `ALF_Giulia_HE_16` (Horizon Edition EU `forza-locator`).
  - *Paired 6-car `fh4 fleet` build (`out/fh4-before` on `origin/master` vs `out/fh4-after`,
    `out/rc/fh4-plate-locators`):* 6/6 pass `port_car.run_lint` (`0 problem(s)`). All 5
    plated cars (`POR_911GT3RS_16`, `JAG_IPACE_18`, `MAZ_MX5_16`, `AST_One77_10`,
    `CHE_BelAir_57`) differ strictly inside the rear plate region (`0` changed pixels outside
    the plate union, `front_max_diff == 0`); plateless control `TOY_1_BajaTruck_93` is
    visually byte-identical (`vehc_digest` unchanged). FM4/FH1 (`car.scene is None`) bypass
    the locator path completely.

## Vanilla plates

Confirmed-static across all 150 vanilla cars.

- **Shared texture:** Every vanilla plate samples the "SAN FRANCISCO / REFLECTIONS / DRV SF"
  plate in the shared chassis atlas `00122b73d1fa1227` (SSIC, 1024 x 512 DXT1), at texels
  505..613 x 454..510: UV0 u 0.4929..0.5986, v 0.8867..0.9971 (upright; v grows downward).
  Some cars add thin edge triangles (plate thickness) at u 0.598..0.600.
- **Material:** Shared paint material — `GLOBAL_Chassis` (`001283358afd1027`) in the full
  entry, `GLOBAL_Chassis_LOD1` in the exterior (255 of 272 full-entry part-0 mask-4 plates;
  11 use `GLOBAL_LOD_Chrome`, 6 `GLOBAL_Chassis_Simple`). Outside the (240, 192, 240) paint
  block the paint shader outputs the atlas texels directly, so plates need no separate texture.
- **Orientation:** Viewed from outside, u grows towards -x on rear plates and +x on front
  plates (DSF +x is car left), v grows downward, CCW winding (outward normal).
- **Size, position, tilt:** Flat quad, 2–26 triangles per end (median 2 rear, 4 front),
  centred on x = 0. Inside exact `PLATE_UV` (texels 505..613 x 454..510, excluding the 2 mm
  edge-bevel rim and dark seam at x = 500): front 0.232..0.356 m wide (Super Car 01 is
  0.265 x 0.115 m at y = -0.079; its earlier 0.99 m box came from a ±0.005 UV margin catching
  4 front-fender triangles at u = 0.488); rear 0.226..0.460 m (Bus 01 is 0.460 x 0.230 m,
  all cars/trucks/vans 0.226..0.375 m, smallest 0.226 x 0.101 m on vanilla 199); ~2.1:1 vs
  the 108 x 57 texel rect (1.9:1). Height over body bottom (`body_y[0]`): front
  0.085..1.091 m (p5 0.152), rear 0.121..0.993 m (p5 0.262). Physical ground clearance
  (`bottom_y - host_ground`, where `host_ground = max(hub_y) - VO3D.p360`, all 150 vanilla
  vehicles, 272 plates): front bottom `+11.86..+139.63 cm` (lowest sid 142 `Rally 01`, p5
  `+22.71 cm`, top max `+155.14 cm` on sid 167 `Bus 02`), rear bottom `+27.09..+114.14 cm`
  (lowest sid 156 `Pick Up 06`, p5 `+34.27 cm`, top max `+130.55 cm` on sid 290); 0/272
  plates clip below ground (#878). Area-weighted tilt (`dd/dy`, + = faces up): front -0.70..+0.28
  (median -0.02; below -0.36 only the Stratos, 217), rear -0.36..+0.63 (median +0.08; '68
  Camaro 146 lowest, Beetle 257 highest). No vanilla plate faces the road by more than 20°
  except the Stratos front (#179).
- **Presence:** 130 cars carry front and rear plates, 11 rear only, 1 front only (Van 06),
  8 none (trucks, vans, buggy, Classic 13).

### Bent plates

Plates split at x = 0 frequently bend round a curved bumper: of 120 front plates with both
halves (exact `PLATE_UV` face triangles, `|nz| > 0.5`), 25 turn by > 2° between halves, 4 by
> 5° ('68 Camaro 158: 23.65° between halves = 11.825° per half, `dd/d|s| = tan(11.825°) =
0.2094`; Eldorado 149: 14.11° / `0.1238`; DB9 133: 9.67° / `0.0846`; Challenger 173: 6.34° /
`0.0554`). Rears (130 two-half plates, face triangles `|nz| > 0.5`): max 5.31° / `0.0463`
(V12 Vantage 135; Saloon 02 124: 4.29° / `0.0374`; Classic 02 132: 3.83° / `0.0335` — an
earlier 9.92° reading on 132 came from side-bevel normals). Converted fallback plates bend up
to vanilla's per-half maximum (`BEND_MAX = 0.21`; #213, #527).

### Vertex semantics

The plate belongs to its panel and crushes, swings and detaches with it (detaching untested,
see `damage.md`):

| Field | Front | Rear |
| --- | --- | --- |
| s9 panel (role) | front bumper 35 (121/131), misc 0 (5), bonnet 4 (3), front structure 37 (2) | rear bumper 36 (73/141), boot lid 5 (34), chassis 38 (32) |
| s9 byte 2 (lamp) | 0 | 0 |
| sky term | 0.35..0.6 typical (227: front 0.49..0.50, rear 0.41..0.59) | same |
| s12 crush | panel's (227: front 0.29..0.34 m, rear 0.15..0.16 m) | same |
| s5 bytes 2, 3 | normal deltas matching the panel | same |
| UV1 | panel's tile in the scratch atlas | same |
| MODL | part 0, panel's own part (all LODs), shadow LOD (mask 1) on chassis | same |

## Forza plates

Confirmed-static. Most Forza cars carry no plate geometry (16–17 rear and 14–16 front across
the full roster; 2 of 40 testdrive cars, `DOD_Durango_99` and `CHE_Express2500Cargo_05`):

- `numberplate` technique quads reference a global plate texture not shipped in car zips.
- `numplate` is the plate lamp (a thin strip above/beside the recess; 14/40 testdrive, 70 across
  the roster), not a plate. It stays trim (`forza_materials.TECHNIQUES`).
- No plate locator exists in `MAXData.xml`, `CarAttribs.xml`, `ShaderSettings.xml` or
  `LiveryMasks/Masks.xml`, and no plate texture in `nodamage.xds`. Most bodies model a rear
  recess or mounting pad, and many model one at the front.

## Converter pipeline (`src/dsfforza/convert/plates.py`)

`forza2dsf.convert` runs `plates.apply` before lamps and the damage plan (after cut-outs and
trim artwork):

1. **Host plates (`host_plates`):** Read from the host's full entry (part 0, mask 4) by UV0
   centroid inside exact `PLATE_UV` on shared-atlas materials. An end gets a plate only if the
   host has one. Size is the host's plate size directly (all 272 vanilla plates lie in
   0.226..0.460 m).
2. **Placement per end (in DSF coordinates after `Placement`):**
   - **Forza `numberplate` quad:** Uses its centre, tilt and exact quad size `(w, h)` (all 34
     Forza quads across 721 cars have aspect 1.83..2.11, matching DSF's 1.90:1 atlas rect),
     2 mm proud; the Forza quad is dropped.
   - **Rear Forza plate pocket (#408):** Rear only (front closed openings are texture-meshed
     intakes that depth cannot distinguish from pockets). From each flat centre-line paint/trim
     cell on the 1 cm LOD-1 depth map, rays walk left, right, up and down to the first wall
     (surface rises 4 mm within 3 cells, floor tilt removed vertically), gap (hole or 2 cm
     step), or stop (lamp, glass, grille, exhaust); badges/artwork decals are ignored. A
     pocket needs left/right walls and an upper or lower wall (other side wall or gap),
     centred within `POCKET_OFF_CENTRE` (11.3 cm), <= 0.80 x 0.32 m, tilt within the recess
     limits, large enough for vanilla's smallest rear plate (0.226 x 0.101 m minus one cell
     for ray-stop offset), and side walls <= 0.2 m deep (excludes diffuser channels/exhaust
     surrounds). Among multiple usable pockets: pockets whose best in-pocket placement still
     covers > `POCKET_EMBLEM_DROP` (10%) emblem/lamp are rejected (`BMW_Z4GT3_10`,
     `FER_FXX_05`); then lamp-lit first (`numplate` strip within `LAMP_REACH` = 2.5 cm across,
     5 cm vertically), then most centre-line seed rows, then nearest the host height. Plate
     reserves 2 cm total horizontally and 1.5 cm total vertically, shifts vertically to
     avoid emblems or lamps (and shrinks down to `VANILLA_MIN_PLATE` when that clears an edge
     emblem completely), and fits its final plane/depth over exact inside-plate cell centres
     (`_plate_cells`, matching `lod_depths`). Without a usable pocket, a rear `numplate` sets
     the height prior using the lamps' area-weighted mesh normals (`lamp_aim`: below for
     downward strips, above for upward bumper lamps, level for flanking inward-facing side
     lamps; box-aspect fallback for closed 3D housings).
   - **Depth-map window search:** 1 cm LOD-1 depth map recording material class, section and
     feature (`FEAT_*`: badge/emblem, lamp, grille, exhaust, wing/spoiler). Flat `trim_art` trims
     (`dsf_trim_gloss`, `dsf_trim_grey`) count as faces; detail trims (`dsf_trim_detail`)
     count as grille (#159). Searches paint/trim windows around x = 0 (offset <= 4 cm), plane
     fit `d = b y + c` < 3 mm RMS, tilt -0.4..+0.8 (down to host tilt if lower, #179). A
     **recess** has a 3-cell border ring >= 4 mm nearer on >= 30% of cells. Priority: best
     recess within 0.3 m of height prior -> plain flat face within 0.15 m -> best recess
     within 0.5 m (#159). Window centres on the face (4 mm plane walk) and shrinks to >= 0.7x.
   - **Host fallback (`fallback_height`, `rest`, `_rest_fallback`; #159, #213, #241, #251,
     #259, #277, #878):** Excludes `FEAT_EXHAUST` (`exhaust*`) and `FEAT_WING`
     (`wing*`/`spoiler*`) from `face_cells` and counts them as hidden obstructions. Searches
     within 0.3 m of prior height and scales (1.0, 0.9, 0.8, min width 0.23 m), requiring
     every candidate plate rectangle to lie wholly inside `dm` (`_in_bounds_window`: unclamped
     rows and columns, bottom `>= max(ground, dm_y0)` and top `<= dm.y1`, preventing a low or
     high plate from sliding off the depth map and scoring only 1–2 clamped edge rows; #878).
     Each candidate **rests** on the
     surface `d + tilt*(y - cy) + bend*|s|` (|tilt| <= 14°, each half bent back <= `BEND_MAX`
     = 0.21, vanilla 158's max), clearing protruding non-mount wing struts/exhausts in the
     window and minimising mean gap (capped at 10 cm). Cost =
     `2 * mean_gap + 0.1 * |dy| + 1.0 * hidden_share + (0.02 if emblem_share > 0.005) +
     0.1 * mixed_section_or_class + 0.05 * shrink`. Hidden features: emblems (badge runs
     <= 0.4 m wide; wider bands are grille artwork), lamps plus a 2 cm `LAMP_MARGIN`, glass,
     exhausts, wings/spoilers (grilles behind plates are allowed). If the margin pushes the
     plate onto > 15% more of an emblem's area (`EMBLEM_AREA`), the marginless pick is kept
     (Evora Type 124). If the best pick still covers > 10% (`LAMP_DROP`) of lamps, wings or
     exhausts, or leaves >= 50% (`UNBACKED_DROP`) of exact inside-plate cells unsupported
     (over an opening > `OPENING`, off the car, off `face_cells`, or over lamp/wing/exhaust/
     glass), that end gets no plate (e.g. ARX-01b/B09 rain lights, 905 Evo/R8/R18/Speed 8/
     Sauber C9 rear wings, Furai exhaust, open-diffuser LMPs, R15 open twin-pillar nose).
   - **Clearance push-out:** +3 mm past the nearest surface under the plate, plus per-LOD
     (1..5) push-out up to 8 cm (`LOD_PUSH_LIMIT`).
3. **Geometry:** Synthetic section `<surface section>_plate_front|rear` on every body LOD
   (one quad, or two quads split at x = 0 when bent), technique `dsf_plate`, vanilla UV0,
   outward normal per half, AO giving sky ~0.48. Downstream `forza2dsf`/`forza_materials`
   assign `GLOBAL_Chassis` (`PLATE_TECHNIQUE` preserves UV0), `damage.section_rule` binds it
   to the underlying panel (or on `body`: front bumper 35 at front; majority of rear bumper /
   boot lid / chassis at rear), `cockpit.SHELL_SKIP` omits it from the cockpit shell, and
   the shadow LOD includes it.

CLI tools: `uv run dsff plates plan <car_dir> --host <id> --png out.png`,
`uv run dsff plates host <archive> --id <id>`, `uv run dsff plates_survey`.

### Rear pocket limits and evidence (#408)

Measured on the 568 surveyed cars with a host rear plate (392 with a usable pocket):

| Limit | Source | Roster sensitivity |
| --- | --- | --- |
| side walls <= 0.2 m | Plate pockets reach 0.177 m (A4 11 race cars), 0.163 (Stingray 67), 0.154 (E-Type 61); non-pockets start at 0.208 (Z06 exhaust), 0.363 (ARX-02a diffuser), 0.376 (250 GTO), 1.397 (M3 GTR diffuser) | 0.18..0.36 m gives identical choices; 0.15 loses Stingray/E-Type; uncapped puts 4 plates in diffusers |
| fit >= 0.226 x 0.101 m - 1 cell | Vanilla smallest rear plate (199) minus ray-stop cell | Drops 0.08 m valance/bumper slots (C5R, Chevelle); keeps Skyline R32 0.10 m pads |
| most seed rows first | In 42 multi-pocket rears, real pocket has median 10 seed rows vs 1–2 for creases/valances/channels | Host height alone misplaces 19 (DBS, Camaro 69); 4 ties break by host height |
| plate lamp within 6 cm | 30/38 horizontal strips sit 0..1.2 cm above pocket top | 4 or 8 cm identical; ignoring lamps misplaces Apollo S |
| search caps (wall 4 mm/3 cells, gap 2 cm, merge 3 cm, off-centre 8 cm, reach 0.45/0.3 m, max 0.80 x 0.32 m) | `RECESS_STEP` from window search; rest are search settings | Width 0.70 loses 24 real pockets; 0.90+ adds vent bands/diffusers; height 0.28 loses 13 |

### Roster results and verification

**Full-roster rear placement (#408, 572 cars, `plates_survey`):**

| Rear Forza evidence | Before #408 | After #408 |
| --- | --- | --- |
| pocket (303) | recess 229 on / 48 off, flat 7 / 6, host 10 / 2, none 1 | pocket 302 on, none 1 |
| pocket+lamp (39) | recess 29 / 7, flat 1 / 0, host 1 / 0, none 1 | pocket 38 on, none 1 |
| pockets (42) | recess 26 / 12, flat 1 / 1, host 1 / 1 | pocket 42 on |
| lamp only (17) | 9 on / 8 off | 12 on / 5 off |
| quad (17) | forza-mesh 16 on, none 1 | same |
| none (154) | recess 77, host 58, flat 13, none 6 | same |

- **Rear misses after #408:** 5 lamp-only cars stay off (2002 Turbo lamps sit below the plate;
  Exige 240, Speedster, Yellowbird, D-Type unchanged). Reviewed pocket misses: Koenigsegg CC8
  (lower trapezoid 10 rows beats panel between lamps 7 rows), Z4 GT3 and Corvette ZR1 70
  (emblem inside pocket), NASCAR Monte Carlo SS 11 (deck pocket), Cobra 427 (lower pocket).
- **Fronts (572 cars):** 16 Forza quads, 98 recess, 86 flat face, 311 host fallbacks (after
  #213/#251: median gap 6.7 mm, worst corner median 17 mm, 246 bent, 159 shrunk; 0 over a
  lamp, 1 over a badge, 38 floating). Rear fallbacks drop from 76 to 62 after #408 (5
  lamp-panel drops on ARX-01b/B09; 1 over a lamp on Evora Type 124; 21 floating).
- **In game (confirmed-runtime):** Verified across VM runs covering BMW M5 (rear boot recess),
  Mazda 2 (front lower grille, rear bumper recess), Golf GTI Mk2 (rear tailgate recess after
  #179, front bumper), Audi S4 / Corrado / Esprit (#179), Delta S4 / Viper GTS-R / Corvette
  Grand Sport / Fiat 595 / 2-Eleven / Chevelle (#213/#241), and ARX-01b / B09 / Zonda C12
  (#251/#259). Confirms DSF draws plates solely from body geometry with no separate plate
  model or UPVH marker.

## Fitted-rule audit

Every rule, constant, threshold and placement heuristic of `convert/plates.py` (and
`plates_survey.py`), audited 2026-11-05 and surveyed across all 150 vanilla vehicles and all
721 cached Forza cars (FH1 + FM4) on 2026-12-16 against AGENTS.md "Rules come from data, never
from fitting". Classes as in `wheels.md` (derived, choice, fitted, unknown, numeric, budget,
tooling).

### 721-car physical survey (#527)

Confirmed-static across all 150 vanilla vehicles (272 plates) and all 721 Forza cars:

- **Exact `PLATE_UV` in `host_plates` (removes `DEFAULT_SIZE` and 0.15 / 0.45 m clamps):**
  In shared chassis atlas `00122b73d1fa1227` (1024 x 512), texel x = 500 (u = 0.4883) is the
  dark seam outside the plate border (x = 503), while `PLATE_UV` covers the plate face
  (texels 505..613 x 454..510). The old ±0.005 UV margin swept 4 front-fender triangles
  (`cu = 0.4882..0.4886`, x = ±0.48 m) on vanilla 189 (`Super Car 01`, host for 9 Forza cars)
  into its front plate, inflating it from 0.265 x 0.115 m (y = -0.079, tilt = -0.396) to
  0.986 x 0.468 m (y = +0.097). Exact `u0 <= cu <= u1 and v0 <= cv <= v1` recovers all 272/272
  vanilla plates with widths strictly in 0.2256..0.4604 m (vanilla 246 `Bus 01` is genuinely
  0.4604 x 0.2302 m, matching `BUS_TOUR_12`'s 0.4627 x 0.2382 m Forza quad), eliminating
  `DEFAULT_SIZE` and the 0.15 / 0.45 m width clamps.
- **`BEND_MAX = 0.21` (vanilla max per-half bend):** Measured on exact `PLATE_UV` outward face
  triangles (`|nz| > 0.5`) across all 150 vanilla vehicles, fronts peak on vanilla 158
  (`'68 Camaro`) at 23.65° *between* halves = 11.825° per half (`tan(11.825°) = 0.2094`,
  `0.21` on `rest()`'s 0.01 grid; next Eldorado 149 at `0.1238`) and rears peak on vanilla 135
  (`V12 Vantage`) at 5.31° / `0.0463` (Classic 02 132 face halves measure 3.83° / `0.0335`).
  Unconstrained Forza front fallback bend across 445 cars also has p95 = 0.210.
- **Forza `numberplate` quad size (removes `allow_up` / 1.3 up-scale):** All 34 Forza
  `numberplate` quads (18 rear, 16 front across 18 cars) measure 0.293..0.463 x 0.144..0.238 m
  with aspect ratios 1.832..2.109 (DSF's 108 x 57 atlas plate is 1.895:1). Using Forza's own
  quad dimensions directly fixes under-sized plates on `BUS_TOUR_12`, `KEN_T440_12`,
  `TOY_CorollaDX_95`, and `CHE_Express2500Cargo_05` (non-positive or non-finite host sizes and
  Forza quad dimensions raise `ValueError`).
  - *Geometric checks on Forza quads:* `DOD_Durango_99` rear upper-edge occlusion rises from
    0.086% to 0.872% at LOD 1 (0.25 mm raster) at Forza's full quad height; `NIS_Leaf_11` has
    a small LOD 4 intersection (omitted by default conversion, which emits LODs 1/3/5);
    `GMC_YukonXL_01` ~20.4% rear body intersection is unchanged before and after.
- **`LAMP_REACH = (0.025, 0.05)` (measured roster gap):** Across all 66 rear `numplate`-lamp
  cars:
  - *Production `pockets()` + `usable_pockets()` pass* (`POCKET_REACH = (0.45, 0.3)`,
    `POCKET_WIDTH = (0.216, 0.80)`, `POCKET_HEIGHT = (0.091, 0.32)`, `side_wall <= 0.20 m`,
    `y_gnd ∈ [0.15, 1.45]`): 547 total rear pockets, 540 usable; 48 lamp-lit pockets across
    47 cars (`BMW_1M_11` has two), all with
    `dx <= 0.0126 m` (`PON_FirebirdTransAm_77` side lamps; 46 other cars `0.000 m`) and
    `dy <= 0.0122 m` (`MCL_MP412C_11`), while unlit usable pockets sit at `dy >= 0.0754 m`
    (`FOR_FocusZX4_05` sub-pocket; `>= 0.116 m` on separate pockets) and the only unrelated
    horizontal offset is `dx = 0.0376 m` (`CHE_Express2500Cargo_05`, `dy = 0.528 m`).
  - *Relaxed survey pass* (`POCKET_REACH = (0.80, 0.50)`, `w ∈ [0.10, 1.50]`,
    `h ∈ [0.05, 0.60]`, `|s| <= 0.40`, `y_gnd ∈ [0.05, 1.55]`): 849 rear pockets total; 529
    inside `POCKET_WIDTH x POCKET_HEIGHT` (`527 <= 0.02 m`), 522 also with `side_wall <= 0.20 m`
    (`520 <= 0.02 m`, `519 < 0.02 m`); 50 lamp-lit cars with `size >= VANILLA_MIN_PLATE - PX`
    and `side_wall <= 0.20 m` (45 within `POCKET_WIDTH x POCKET_HEIGHT`; including wide
    `AST_DB5Vantage_64` at `w = 0.86 m`, `dy = 0.0270 m`). `(0.025, 0.05)` is the midpoint of
    `(0.0126, 0.0376) x (0.0270, 0.0754)` (0/721 cars change).
- **Roster review of all 152 changed cars (229 changed plates, `out/plates-survey/review-527/`):**
  All 152 changed cars were visually inspected on contact sheets (`review_moved_and_host189.jpg`,
  `review_forza_mesh.jpg`, `review_bend.jpg`, `review_remaining_1..4.jpg`): 14 moved / host-189 /
  source plates (including `SUB_LegacyB4GT_05` front `ds = 5 mm`), 31 Forza-mesh sizes (17 cars),
  34 bend-changed plates (32 at `0.20 -> 0.21`, plus `JAG_Etype_61` `0.13 -> 0.14` and
  `SHE_GT500KR_68` `0.06 -> 0.07`; 5 also adjust width, 6 tilt, and 27 depth), 144 pure
  bevel-excluded width plates (`0.3..4.1 mm`
  narrower), and 6 bevel plates with tiny secondary height/pose deltas (`PON_Firebird_68` rear
  `dh = 1.8 mm, dy = 0.9 mm`; `MAZ_Roadster_07` front `dh = 1.4 mm`; `SUB_LegacyB4GT_10` front
  `dh = 1.2 mm`; `LAM_Murcielago_05` front `dh = 0.2 mm`; `MAZ_MX5SL_10` and
  `FOR_MustangCobraR_00` rears `dt = 0.001, dd = 0.1 mm`). Zero misses among the 150 bevel
  plates; one floating-LMP miss (`AUD_2_R15_11` rear, #277).
- **Rules that stay `TODO(fit, #527)` (continuous roster distributions, no clean physical gap):**
  - *`POCKET_OFF_CENTRE = 0.08 m`:* inactive on all 721 cars (production pass: 540 usable
    pockets, 537 `<= 0.02 m` after rounding the 20 mm Koenigsegg boundary, 0 `> 0.08 m`, max
    `0.0750 m` on `GMC_YukonXL_01`; `LOT_Cortina_66` measures `44.58 mm` in production and
    `74.58 mm` in the relaxed pass; relaxed pass: 529 in `POCKET_WIDTH x POCKET_HEIGHT`,
    0 `> 0.08 m`), retained as a fitted guard against asymmetric off-centre pockets until derived.
  - *Pocket upper bounds & ray params:* widths taper smoothly past 0.80 m (real wide pockets
    `0.82..0.86 m` on `LAM_LP7004_12`, `FIA_595_68`, `VOL_XC70_12`, `AST_DB5Vantage_64`
    overlap full-width trunk panels `0.82..0.94 m`); heights taper smoothly past 0.32 m;
    `POCKET_RISE` finds 32/37/38/37/37 of 38 lamp-lit pockets for 1..5 cells; `POCKET_GAP`
    is flat 38/38 over 0.01..0.03 m.
  - *`choose_pocket` most-rows rule:* 48 multi-pocket rears across 721 cars (note `#693`
    already eliminated `KOE_CC8_02`'s false lower trapezoid), but `PAG_ZondaCinque_09` (6 vs 5)
    and `#446` misses remain.
  - *Height band 0.15..1.45 m:* vanilla spans 0.085..1.091 m, Forza quads 0.338..1.183 m,
    Forza lamps 0.385..1.324 m; removing 1.45 changes 0/721 cars, while lowering 0.15 lets
    `SHE_CobraDaytona_65` front take a `tilt = +0.74` lower nose lip at 0.145 m.
  - *Window search & prior:* on 38 ground-truth lamp-lit rear pockets, `surf_cover` is
    0.9965..1.000, `rms` is 0..3.3 mm (p95 2.5 mm), `proud` is 0..0.61 (p50 0.23); host prior
    `|actual_y - host_y|` is smooth (p50 10..21 cm, p90 17..39 cm, max 65 cm).
  - *Fallback costs, `BRACKET_TILT`, `BADGE_BAND`, `face_cells`:* `BRACKET_TILT = 0.25` is hit
    by 180/445 front and 38/95 rear fallbacks (continuous unconstrained tilt up to 0.80);
    `BADGE_BAND = 0.4 m` sits inside a smooth run-width distribution (0.15..0.95 m) where wide
    wordmarks/bezels overlap grille strips; `face_cells` depth from frontmost centre surface
    runs continuously to 0.28 m front and 0.99 m rear.
  - *`LOD_PUSH_LIMIT = 0.08 m`:* true `LOD k vs LOD 1` surface shift on the plate window peaks
    at 4.27 cm (rear) / 3.36 cm (front) on LOD 3 across all 721 cars, but LOD 5 forms a smooth
    tail up to 21.17 cm (p95 6.3 cm, p99 11.7 cm, ~30 plates > 8 cm, no gap); on LOD 1 itself
    re-rasterizing on the plate window can hit narrow fins falling between `plan_end` cell
    centres (`POR_17_962C_87` centre fin, 16.7 cm).

### 721-car rear pocket & plate-lamp survey (#446)

Confirmed-static across all 721 cached Forza cars (FH1 + FM4, `plates_survey` on `origin/master`
vs `fix/plates-rear-placement-446`, 0 errors; review sheets in `out/plates-survey/review/`):

- **Multi-pocket rears (47 unlit + 4 lamp-lit across 721 cars):** Visual review of all 51
  multi-pocket rears (`sheet_multi_distinct.jpg`, `sheet_multi_close.jpg`) shows 50/51 already
  land in the car's real plate pocket (`KOE_CC8_02` has a single pocket at `y = +0.27` after
  #693; `SHE_Cobra427_65` sits between its rear bumperettes). The sole miss (`BMW_Z4GT3_10`)
  is a fake trunk pocket formed by rear wing uprights over the BMW roundel, resolved by
  `POCKET_EMBLEM_DROP` below.
- **`POCKET_EMBLEM_DROP = 0.10` (measured roster gap):** Across all 465 rear-pocket cars
  (exact inside-plate cell centres, `_plate_cells`), 457 cover 0.0% emblem/lamp, 6 real plate
  pockets cover 0.37%–6.06% (edge badges on `BMW_M5_12` / `BMW_M5Design_12` 0.37% and
  `BMW_M635CSi_84` 0.64%, internal trim/bezels/keyholes on `MER_300SEL_72` 2.80%,
  `CHE_CorvetteZR1_70` 4.17%, `FOR_Pinto_71` 6.06%), while the 2 emblem-blocked non-pockets
  cover 13.29% (`FER_FXX_05`, Ferrari prancing horse inside a 0.5 cm rear-grille crease) and
  21.21% (`BMW_Z4GT3_10`, BMW roundel between rear wing pylons). Rejecting pockets above
  `0.10` (midpoint of the empty 6.1%–13.3% gap, matching `LAMP_DROP`) moves `BMW_Z4GT3_10` to
  the clean rear recess below its roundel (`y = -0.033`, `badge = 0.0%`) and `FER_FXX_05` to
  the flat rear panel below its grille (`y = -0.084`, `rms = 0.7 mm`, `badge = 0.0%`).
- **In-pocket edge-badge clearance (`_fit_in_pocket`) and exact inside-plate cells
  (`_plate_cells`):** `plan_end` and `place_in_pocket` previously sliced `round..round+1`,
  sampling cells up to 5 mm outside the plate rectangle (up to 1 cm extra width/height), unlike
  `lod_depths`'s exact plate window. Switching pocket placement and depth/plane fitting to
  exact inside-plate cell centres (`ceil..floor+1`) plus shrinking in-pocket (never below
  `VANILLA_MIN_PLATE` or `MIN_FIT`) only when that completely clears an edge emblem/lamp
  (`hid == 0.0`) pulls floating pocket plates flush onto their pocket floors while keeping
  real plates over flush internal bezels/keyholes (`CHE_CorvetteZR1_70`, `FOR_Pinto_71`,
  `MER_300SEL_72`) full-sized:
  - `PAG_ZondaCinque_09`: opening 100% -> 0%, depth +105 mm (`gap_med = 13.9 mm`, matching
    `lod_depths` to 0.1 mm).
  - `HON_CivicMugen_04`: `gap_med` 63.3 -> 4.5 mm (no shrink).
  - `BMW_M5_12` / `BMW_M5Design_12`: `gap_med` 51.9 -> 5.2 mm, `badge` 0.4% -> 0.0%
    (`0.357 x 0.155 -> 0.339 x 0.147`).
  - `FER_250GT_60`: `gap_med` 46.3 -> 6.1 mm.
  - `BMW_M635CSi_84`: `gap_med` 42.8 -> 3.1 mm, `badge` 0.6% -> 0.0%
    (`0.261 x 0.122 -> 0.248 x 0.116`).
  - `SAL_S331Supercab_08`: `gap_med` 34.4 -> 3.2 mm; `FOR_MustangMach1_71`: 28.4 -> 5.8 mm.
- **`lamp_aim` and `LAMP_AIM_MIN = 0.2` (derived from Forza `numplate` normals):** Measuring
  the area-weighted vertex normal `(inw, ny)` of Forza's rear `numplate` emitter triangles
  across all 64 rear `numplate` cars cleanly separates all 61 directional cars into three
  disjoint groups with empty gaps:
  - 53 downward strips: `ny ∈ [-1.000, -0.300]`, `inw ∈ [-0.299, +0.047]` (plate below);
  - 4 upward bumper lamps (`BMW_2002Turbo_73`, `FER_250GT_60`, `LAN_DeltaS4_86`,
    `NIS_Skyline2000GTR_71`): `ny ∈ [+0.350, +0.995]`, `inw ∈ [-0.011, +0.007]` (plate above);
  - 4 flanking inward-shining side-lamp pairs (`EAE_Speedster_12`, `JAG_Etype_61`,
    `PON_FirebirdTransAm_77`, `RUF_Yellowbird_87`): `inw ∈ [+0.543, +0.989]`,
    `ny ∈ [-0.022, +0.060]` (plate level);
  - 3 closed 3D housings (`CHE_Express2500Cargo_05`, `KOE_CCXR_09`, `FER_Dino246_69`):
    opposing faces cancel to `max(inw, |ny|) <= 0.064` (box-aspect fallback; `0.2` is the
    midpoint of the empty `0.064..0.350` gap).
  All 7 cars whose `prior_y` changes move strictly toward their real plate (`BMW_2002Turbo_73`
  upgrades from `host` fallback to `flat` on the rear panel; `RUF_Yellowbird_87` window RMS
  drops 2.1 -> 0.9 mm; `EAE_Speedster_12` prior lands within 1.8 cm of its recess; all 17
  lamp-only rears visually verified on `sheet_lamp_only17.jpg`).
- **Roster diff (`plates_survey`, 721 cars):** 0 front plates change; 6 rear plates change
  source/centre/size (`BMW_Z4GT3_10`, `FER_FXX_05`, `BMW_M5_12`, `BMW_M5Design_12`,
  `BMW_M635CSi_84`, `BMW_2002Turbo_73`), 42 keep position/size with depth >= 5 mm or
  `|dtilt| >= 0.03`, and 221 make < 5 mm / < 0.03 tilt refinements (max `gap_med` increase
  0.61 mm across all 221). Rear floating drops 45 -> 38, corners off > 3 cm drop 70 -> 61,
  rear over-a-badge drops 9 -> 7, across-sections drops 56 -> 54. `CHE_2_MonteCarloSS_11`
  (NASCAR body with no road plate recess) remains on its `recess` fallback because real narrow
  pockets (`BUG_EB110SS_92`, `FOR_Fairlane_64`, `FER_458Spider_12`, `NIS_SkylineGTR_93`) share
  the same ~0.18 x 0.085 m size range.
- **Paired `render_compare diff` (`out/rc/plates-446`, 8 cars vs `origin/master`):** 6 changed
  cars drawn differently (plates region only, plus uncovered badges on `BMW_Z4GT3_10` and
  `FER_FXX_05`; 0 new findings), 2 controls unchanged (`BMW_M3E30_91` unchanged, `KOE_CC8_02`
  renders alike `0.573 -> 0.573`). `BMW_Z4GT3_10` score `3.573 -> 2.456` (fixed: `badges: 96%
  not drawn`, `plates: over badges 15%`), `FER_FXX_05` score `5.646 -> 5.261` (fixed: `badges:
  38% not drawn`).
- **In-game VM verification (`confirmed-runtime`, `tools/wsb/run-series.ps1 -Vm`):** Paired
  before (`vm2-20261221-084121`, `origin/master`) vs after (`vm2-20261221-084444`, branch)
  runs on all 6 changed cars (`BMW_Z4GT3_10`, `FER_FXX_05`, `PAG_ZondaCinque_09`,
  `BMW_M5_12`, `BMW_2002Turbo_73`, `RUF_Yellowbird_87`, `-Views rear -Palette 0`), 6/6
  spawned and captured cleanly with 0 crashes; rear plates render flush without clipping,
  floating, or z-fighting, and badges on `BMW_Z4GT3_10` and `FER_FXX_05` are uncovered.

### 721-car floating-fallback & non-mount survey (#277)

Confirmed-static across all 150 vanilla vehicles (272 plates) and all 721 cached Forza cars
(FH1 + FM4, `plates_survey` on `origin/master` vs `fix/plates-floating-fallbacks-277`, 0
errors; all 25 changed plates visually reviewed on 3D contact sheets
`out/plates-survey/review-277/changed_sheet_{1,2}.jpg`):

- **Non-mount sections (`FEAT_WING`, `FEAT_EXHAUST`) in `face_cells` and `fallback_height`:**
  Across all 721 cars on `origin/master`, 6 host-fallback rear plates mounted onto non-mount
  sections — 5 onto rear wings (`winga`: `AUD_2_R8_06`, `AUD_3_R18TDI_11`, `BEN_7_Speed8_03`,
  `MER_63_SauberC9_89`, `PEU_3_905EVO_93`) and 1 onto a centre exhaust (`exhausta`:
  `MAZ_Furai_08`, where `FEAT_EXHAUST` was in `hidden` but not excluded from `face_cells`, so
  `round(cover, 1)` still ranked the exhaust pipe first). Meanwhile, `FOR_SVTRaptor_12` puts
  its entire stock pickup bed and rear step bumper (with its real `pocket` plate) in `winga`
  and `JEE_Wrangler_12` puts its rear spare-tire cover in `winga`; keeping `wing*`/`spoiler*`
  geometry in `depth_map` (and leaving `pockets`/`window_search` untouched) while tagging
  `wing*`/`spoiler*` as `FEAT_WING` (preserving `FEAT_LAMP` on spoiler brake lights),
  excluding `FEAT_WING` and `FEAT_EXHAUST` from `face_cells` and adding `FEAT_WING` to
  `hidden` removes all 6 wing/exhaust fallback mounts without touching `FOR_SVTRaptor_12` or
  `JEE_Wrangler_12`. Resting fallback plates against `on_face | (finite & non_mount)` prevents
  a plate from hiding behind protruding wing pylons only to be pushed out by `lod_depths`.
- **Obstruction drop (`on_lamp + on_non_mount > LAMP_DROP = 0.10`):** Generalising the
  existing 10% lamp obstruction drop to `lamp | wing | exhaust` sits cleanly in an empty
  721-car roster gap: real road cars sit at `0.0%..5.3%` (`LOT_EvoraType124_10` max at
  `5.3%`, next `PAG_ZondaC12_99` `0.8%`), while obstructed race prototypes sit at
  `10.4%..34.6%` (`PEU_3_905EVO_93`, `ACU_ARX01b` x3, `AUD_2_R15TDI_09`, `BEN_7_Speed8_03`,
  `PAN_11_LMP_03`, `MER_63_SauberC9_89`).
- **Majority-backed fallback rule (`UNBACKED_DROP = 0.50`):** A fallback plate whose best
  resting pose leaves `>= 50%` of its exact inside-plate cells unsupported (over an opening
  `> OPENING`, off the car, off `face_cells`, or over lamp/wing/exhaust/glass) has no solid
  mounting face at that end and is dropped:
  - *Rear (all 102 fallback cars):* every road car sits at `<= 20.0%` unbacked
    (`SPA_CodatroncaTS_10` `20.0%`, `PAG_ZondaC12_99` `17.4%`, `AH_3000_65` `9.1%`,
    `LAM_SestoElemento_11` `3.4%`, all other road cars `<= 2.6%` — a 30 percentage point
    margin below `50%`), while 22 open-diffuser / open-bay race prototypes sit at
    `50.0%..100.0%` unbacked.
  - *Front (all 444 fallback cars):* `AUD_2_R15_11` (open twin-pillar nose) sits at `63.6%`
    unbacked, separated by an empty `47.0%..63.6%` gap from `ACU_66_ARX02a_09` x2 (`47.0%`)
    and road cars (`<= 45.5%`, `DET_Pantera_71`).
  - *Vanilla DSF check (150 vehicles, 272 plates):* 138/141 vanilla rear plates have
    `opening < 7%` (median `0.0%`, p95 `0.0%`), while vanilla front plates routinely mount on
    brackets over grilles/intakes with `25%..50%` opening and `30..85 mm` gap (15/131 vanilla
    fronts have `opening >= 25%`, e.g. Tanner's Challenger `62` `46.2%` / `49.3 mm`, Charger
    `175` `39.5%` / `85.3 mm`, Beetle `257` `50.0%` / `39.1 mm`), confirming that curved-bumper
    and grille-bracket road-car fronts (`HON_CRXsi_91`, `SUB_LegacyRS_90`, `DET_Pantera_71`,
    `PON_FirebirdTransAm_69`, `MG_MGB_65`, `AST_DB7Zagato_03`, etc.) should stay mounted.
- **Roster diff (`plates_survey`, 721 cars, 0 errors):** 25 plates change across 24 cars (24
  rear, 1 front; **0 road cars changed or dropped**, **25/25 verified clean on 3D contact
  sheets with 0 misses**): all 6 wing/exhaust fallback mounts eliminated (`PEU_3_905EVO_93`,
  `MAZ_Furai_08`, `AUD_2_R8_06`, `AUD_3_R18TDI_11`, `BEN_7_Speed8_03`, `MER_63_SauberC9_89`),
  plus 18 open-diffuser race prototype rears (`AST_007/6_AMRLola`, `AST_009_AMROne_11`,
  `AUD_2/14_R10`, `AUD_2_R15TDI_09`, `AUD_2_R15_11`, `BMW_15_LMR_99`, `CHE_55/89/99_FLM09_10`,
  `FER_12_333SP_98`, `MAZ_55_787B_91`, `PAG_ZondaR_10`, `PAN_11_LMP_03`, `POR_26_GT1_98`,
  `SUZ_1_SX4_11`, `TOY_3_GT1_99`) and 1 open-nose front (`AUD_2_R15_11`). Rear host-fallback
  floating drops `32 -> 11` (all-source rear floating `38 -> 17`), rear host-fallback corner
  off > 3 cm drops `49 -> 25` (worst corner p75 `126 -> 43 mm`, median `30 -> 17 mm`, median
  gap `11.0 -> 8.6 mm`), rear across-sections drops `54 -> 41`, rear over-a-badge drops
  `7 -> 6`, front host-fallback floating drops `44 -> 43`.
- **Remaining open items from #277:** 4 prototype rears with `< 50%` unbacked (`PEU_9_908_09`,
  `PEU_10_908_11` `46.2%` open; `NIS_32_R390GT1_98` `37.9%`; `CAD_6_LMP_02` `4.5%`, `77 mm`
  gap), `RAD_SR8LM_10` (`27.3%` open on its rear beam), 6 road-car rears with `0..17%` opening
  and `32..43 mm` gap (`PAG_ZondaC12_99`, `AH_3000_65`, `LOT_2Eleven_09`, `PAN_050_Abruzzi_11`,
  `HUD_Hornet_52`, `NIS_R390_98`), and 43 front fallbacks (curved/grille road-car brackets
  matching vanilla DSF plus LMP/GT noses with `<= 47%` opening) have continuous distributions
  without a clean non-fitted physical separator and stay untouched. Two unrelated low-nose
  front plates clipping below ground (`AUD_2_R8_06`, `RAD_SR8LM_10`) were filed as #878.
- **Paired `render_compare diff` (`out/rc/plates-277`, 7 cars vs `origin/master`):** 5 changed
  prototypes drawn differently (`plates` region only; 0 new findings) and 2 road-car controls
  unchanged (`BMW_M3E30_91`, `NIS_370Z_10`). `MAZ_Furai_08` score `2.046 -> 0.811` (fixed:
  `plates: over trims 29%, chrome 71%`, `chrome: 53% not drawn`); `PEU_3_905EVO_93`
  `0.19 -> 0.19`, `AUD_2_R15_11` `1.541 -> 1.541`, `BMW_15_LMR_99` `4.18 -> 4.18`,
  `AUD_2_R8_06` `1.665 -> 1.665`.
- **In-game VM verification (`confirmed-runtime`, `tools/wsb/run-series.ps1 -Vm`):** Paired
  before (`vm2-20261221-094332`, `origin/master`) vs after (`vm2-20261221-094702`, branch)
  runs on all 5 changed prototypes (`PEU_3_905EVO_93`, `MAZ_Furai_08`, `AUD_2_R15_11`,
  `BMW_15_LMR_99`, `AUD_2_R8_06`, `-Views rear,front -Palette 0`), 5/5 spawned and captured
  cleanly with 0 crashes; wing mounts (`905 Evo`, `R8`), exhaust mount (`Furai`), and
  floating open-diffuser plates (`R15`, `V12 LMR`) are gone with clean rear geometry.

### 721-car ground-clearance & depth-map bounds survey (#878)

Confirmed-static across all 150 vanilla vehicles (272 plates) and all 721 cached Forza cars
(FH1 + FM4, `plates_survey` on `origin/master` vs `fix/plates-ground-clip-878`, 0 errors;
all changed cars visually reviewed on 3D contact sheet
`out/plates-survey/review-878/offline_before_after.jpg`):

- **Vanilla physical ground clearance (150 vehicles, 272 plates):** Relative to
  `host_ground = max(hub_y) - VO3D.p360`:
  - *Front (131 plates):* `bottom_y - ground` spans `+11.86..+139.63 cm` (lowest sid 142
    `Rally 01`, p5 `+22.71 cm`, median `+35.59 cm`), `top_y - ground` peaks at `+155.14 cm`
    (sid 167 `Bus 02`).
  - *Rear (141 plates):* `bottom_y - ground` spans `+27.09..+114.14 cm` (lowest sid 156
    `Pick Up 06`, p5 `+34.27 cm`, median `+52.86 cm`), `top_y - ground` peaks at `+130.55 cm`
    (sid 290).
  - **0 of 272** vanilla plates clip below ground.
- **Candidate generator bounds audit (`src/dsfforza/convert/plates.py`):**
  - `pockets()` rejects rays reaching `dm` boundaries (`"open"`), keeping all 463 rear
    pockets strictly inside `dm` (`bot_gnd >= +18.75 cm`, `top_gnd <= +113.15 cm`).
  - `window_search()` requires a 3-cell border ring inside `dm` (`top >= 3`,
    `top + wrows + 3 <= height`, `c0 >= 3`, `c0 + wcols + 3 <= width`) and `y - ground` in
    `[0.15, 1.45]`, keeping all 324 `recess`/`flat` plates strictly inside `dm`
    (`bot_gnd >= +14.46 cm`, `top_gnd <= +109.56 cm`).
  - `fallback_height()` previously clamped `r = slice(max(0, ...), min(height, ...))` without
    checking `y - h/2 >= max(ground, dm_y0)` or `y + h/2 <= dm.y1`, and `_rest_fallback()`
    averaged `unbacked` only over `_plate_cells()`'s clamped in-bounds rows. On low-nose cars
    whose `prior_y - PRIOR_BAND` reached below `dm_y0 = ground + 0.05`, a candidate plate
    sliding off the bottom of `dm` kept only the bottom 2 rows (the flat front splitter edge),
    scoring `cover = 1.0` and `gap = 3 mm` while 83% of the plate sat off `dm` and up to
    5.1 cm below ground.
  - **Derived geometric fix (`_in_bounds_window`, `_rest_fallback`):** `fallback_height` now
    skips any candidate whose plate rectangle or row/column span leaves `dm` or drops below
    `ground` (`y - h/2 >= max(ground, dm_y0)`, `y + h/2 <= dm.y1`, `0 <= r0 < r1 <= height`,
    `0 <= c0 < c1 <= width`), and `_rest_fallback` divides backed cells by the full unclamped
    plate cell count so any out-of-bounds rows count as unbacked.
- **Roster diff (`plates_survey`, 721 cars, 0 errors):**
  - **0/721 cars** clip below ground or extend outside `dm` after the fix (before: 2 front
    plates below ground; after: 0, lowest front bottom `+6.46 cm` on `TOY_3_GT1_99`, lowest
    rear bottom `+15.08 cm` on `PEU_10_908_11`, highest front top `+103.28 cm` on
    `HUM_H1Alpha_06`, highest rear top `+130.19 cm` on `BUS_TOUR_12`).
  - **Exactly 2 plates change across all 721 cars (0 collateral changes, 2/2 verified clean
    on 3D contact sheet with 0 misses):**
    - `AUD_2_R8_06` (host 226) front: `y_gnd +0.92 cm (bottom -5.14 cm)` on `body` ->
      `y_gnd +22.92 cm (bottom +17.47 cm)` on `hooda` (`0.237 x 0.109 m`, `tilt +0.25`,
      `bend 0.00`, `gap_med 16.2 mm`, `opening 0.0%`).
    - `RAD_SR8LM_10` (host 248) front: `y_gnd +1.32 cm (bottom -4.35 cm)` on `bumperFa` ->
      `y_gnd +16.32 cm (bottom +11.21 cm)` on `bumperFa` (`0.234 x 0.102 m`, `tilt +0.25`,
      `bend 0.21`, `gap_med 18.4 mm`, `opening 30.8%`, cleanly below the nose badge).
- **Paired `render_compare diff` (`out/rc/plates-ground-878`, 5 cars vs `origin/master`):**
  2 changed (`AUD_2_R8_06` `1.665 -> 1.665`, `RAD_SR8LM_10` `2.997 -> 2.997`; `plates` region
  moved cleanly onto the nose, 0 new findings) and 3 unchanged controls byte-identical
  (`TOY_3_GT1_99`, `BMW_M3E30_91`, `NIS_370Z_10`).
- **In-game VM verification (`confirmed-runtime`, `tools/wsb/run-series.ps1 -Vm`):** Paired
  before vs after headless VM runs on `AUD_2_R8_06` and `RAD_SR8LM_10` (`vm1-20261221-102120`
  before vs `vm1-20261221-102340` after, `-Views front,nose -Palette 0`; plus nose-view pair
  `vm1-20261221-102642` before vs `vm1-20261221-102838` after on `AUD_2_R8_06`, `-Views nose
  -ShotSeconds 2 -Palette 0`): 2/2 spawned and captured cleanly with 0 crashes; before, both
  front plates clipped visibly into the asphalt below the front splitter; after, both sit
  cleanly on the nose well above the splitter and ground with zero clipping or z-fighting.

### 721-car `trim_art` pocket-ray & remaining #527 bounds survey

Confirmed-static across all 150 vanilla vehicles (272 plates) and all 721 cached Forza cars
(FH1 + FM4, `plates_survey --ref master=origin/master`, 0 errors; all 22 changed rear plates
visually reviewed on 3D before/after contact sheets
`out/plates-survey/review-527-v2/sheet_v2_{1..3}.jpg`):

- **Why `LAM_Gallardo_05` shifted 76 mm while `DOD_ChallengerSRT8_09` needed `trim_art`:**
  In `forza_materials.TECHNIQUES`, the only exterior techniques mapping to
  `cls == CLASS["textured"]` (4) with `feat == 0` are `dsf_trim_art` (3D trim geometry whose
  UV chart has varying RGB565 texels) and cabin `interior`/`gauge_*`. `pocket_ray()` previously
  skipped `feat == FEAT_BADGE or (cls == CLASS["textured"] and feat == 0)`, assuming textured
  `feat == 0` cells were flat decals. That blinded `pocket_ray()` to both 3D walls and 3D gaps
  formed by `dsf_trim_art` trim:
  - On `LAM_Gallardo_05`, the protruding 3.4 cm lower diffuser/bumper trim (`body`
    `dsf_trim_art@0.25~misc`/`~frame`) was skipped for 16 consecutive cells, stretching the
    yellow `bumperRa` recess (`0.70 x 0.13 m`, walls 4/4/7/3 cm) into a `0.70 x 0.29 m`
    pocket (`walls 4/4/7/- cm`) that dropped the plate 76.5 mm below its recess (`gap_med`
    35.7 mm).
  - On `TES_RoadsterS_11` (4.1 cm recessed `body` `dsf_trim_art` diffuser) and `fer_f142_10` /
    `FER_458Spider_12` (2.2 cm recessed `bumperRa` `dsf_trim_art` surround above the triple
    exhausts), skipping the drop hid the lower `"gap"`, losing or truncating the real pocket.
  - Meanwhile, keeping `dsf_trim_art` at `cls = 4` (outside `SURFACE_CLASSES = (1, 2)`) keeps
    `window_search()` off recessed textured grilles such as `DOD_ChallengerSRT8_09`'s front
    upper grille (`dsf_trim_art@0.75~plastic2`); globally dropping `split_trim_art` tags moves
    140 front plates (89 by >= 2 cm) and 64 rear plates (40 by >= 2 cm) across the 721-car
    roster.
  - Removing `or (cls == CLASS["textured"] and feat == 0)` from `pocket_ray()` lets flush
    textured trim naturally continue across the floor while 3D trim walls and gaps bound the
    pocket.
- **`POCKET_OFF_CENTRE = VANILLA_MIN_PLATE[0] / 2` (`0.113 m`, derived):** A plate of
  vanilla's smallest rear width (`0.226 m`, vanilla 199) centred at `s = centre[0]` still
  straddles `x = 0` iff `|centre[0]| <= 0.113 m`. Across all 150 vanilla vehicles, centred
  plates sit at `|x| <= 0.0059 m` (front, 121/131) / `<= 0.0145 m` (rear, 131/141) vs
  side-mounted plates at `>= 0.3145 m` (front) / `>= 0.3330 m` (rear); across all 721 Forza
  cars (555 usable rear pockets), `|centre[0]|` peaks at `0.0750 m` (`GMC_YukonXL_01`, uses
  `forza-mesh`; max pocket-placed `0.0453 m` on `SHE_Cobra427_65`, `0.0446 m` on
  `LOT_Cortina_66`, 551/555 `<= 0.010 m`) with 0 pockets in `(0.075, 0.45)`. Changes 0/721 cars.
- **`VANILLA_PLATE_GROUND = (0.1186, 1.5514)` m replaces magic `0.15..1.45 m` (derived):**
  Uses the exact physical plate ground-clearance envelope across all 150 vanilla vehicles
  (lowest bottom `+11.86 cm` on sid 142 `Rally 01`, highest top `+155.14 cm` on sid 167
  `Bus 02`; #878). In `window_search()`, checking `cy - base[1]/2 - ground >= 0.1186` and
  `cy + base[1]/2 - ground <= 1.5514` naturally rejects `SHE_CobraDaytona_65`'s `0.145 m` nose
  lip (bottom `+8.65 cm`); in `pockets()`, checking `centre[1] - VANILLA_MIN_PLATE[1]/2 - ground
  >= 0.1186` rejects `TOY_6_Supra_05`'s `0.16 m` rear diffuser slot (min-plate bottom
  `+10.95 cm`). Changes 0/721 cars.
- **`choose_pocket` flat centre-line floor height (`p.seeds`, roster-verified choice rule):**
  `p.seeds * PX` is the usable flat centre-line floor span (rows passing flat-floor, tilt, and
  4-wall checks). Across all 721 cars (57 multi-pocket rears: 6 lamp-lit, 51 unlit), the real
  plate pocket has median `11` seed rows (p10 `3`, max `19`) vs runner-up creases/valances at
  median `2` rows (p90 `7`), with only 2 ties (`JOS_JT1_10` 2 vs 2, `TOY_YarisS_08` 7 vs 7,
  both broken cleanly by `prior_y`). All 57/57 multi-pocket rears land on the real pocket (all
  51 master multi-pocket rears audited in #446 + 8 newly multi-pocket rears audited here, 0
  misses).
- **Roster diff (`plates_survey`, 721 cars, `origin/master` vs working tree, 0 errors):**
  Exactly **22 rear plates change** (0 front plates change): `pocket` 463 -> 468 (`recess`
  107 -> 105, `host` 73 -> 70), `floating` 17 -> 15, `corner off > 3 cm` 37 -> 33, `across
  sections` 41 -> 38, `over a badge` 6 -> 7. Visual review of all 22/22 cars on 3D contact
  sheets (`out/plates-survey/review-527-v2/sheet_v2_{1..3}.jpg`): **21/22 clean improvements
  or refinements** (`LAM_Gallardo_05` +76.5 mm, gap 35.7 -> 4.0 mm; `HON_NSXR_05` +40.0 mm,
  gap 31.2 -> 3.5 mm; `TES_RoadsterS_11` host -> pocket -127.4 mm; `fer_f142_10` /
  `FER_458Spider_12` -52 mm into full 20 cm recess; `NIS_3_FairladyZ_03` -50 mm below twin
  vents; `DET_Pantera_71` +91.4 mm, `ALF_Montreal_70` +70.0 mm, `SAL_S331Supercab_08` +40.0 mm,
  `SUB_S204_06` +30.0 mm, `FER_612_04` -25.4 mm, `POR_914_70` -20.0 mm, `FER_512TR_91` +20.0 mm,
  plus 8 <= 10 mm centring refinements), **1 miss**: `FER_83_F430GT_10` (race car whose dark
  plain-trim rear fascia becomes a `0.80 x 0.15 m` pocket covering `6.41%` of its central
  Ferrari prancing-horse emblem, below `POCKET_EMBLEM_DROP = 0.10`, with `25.4 mm` median gap).
- **Remaining continuous-distribution fits (keep `TODO(fit, #527)`):** `BRACKET_TILT = 0.25`
  is hit by 183/443 front (101 at `+0.25`, 82 at `-0.25`) and 28/73 rear (12 / 16) fallbacks;
  `prior_y` (`host_box_prior` vs direct `host_y` on 485 ground-truth rears: p50 `10.4` vs
  `10.3 cm`, p90 `30.9` vs `30.5 cm`, max `65.2` vs `48.8 cm`) remains a vanilla-host prior
  because Forza carries no plate-height field on unplated/unlit cars; window/fallback/pocket
  weights and `LOD_PUSH_LIMIT` retain smooth distributions with no clean physical gap.
- **Paired `render_compare diff` (`out/rc/plates-527`, 7 cars vs `origin/master`):** 5 changed
  cars drawn differently in `plates` only with 0 new findings (`LAM_Gallardo_05` `1.0 -> 1.0`,
  `TES_RoadsterS_11` `7.261 -> 7.261`, `HON_NSXR_05` `3.645 -> 3.645`, `fer_f142_10`
  `4.464 -> 4.464`, `NIS_3_FairladyZ_03` `0 -> 0`) and 2 controls byte-identical
  (`DOD_ChallengerSRT8_09`, `BMW_M3E30_91`).

### Host-free plate audit (#527, confirmed-static)

The vanilla pass used all 150 full entries in `Install/dngvehicles.sp`, part 0,
mask 4, with the same atlas materials and UV centroid test as `host_plates`.
These are projected dimensions. Each cell gives minimum / median / maximum.

| Measurement | Front (131) | Rear (141) |
| --- | --- | --- |
| Width (mm) | 232.42 / 259.77 / 355.47 | 225.59 / 260.25 / 460.45 |
| Height (mm) | 100.59 / 123.05 / 164.06 | 100.59 / 122.07 / 230.22 |
| Bottom above ground (mm) | 118.60 / 355.86 / 1396.32 | 270.92 / 528.65 / 1141.39 |
| Top above ground (mm) | 242.14 / 477.71 / 1551.35 | 394.70 / 657.34 / 1305.45 |
| Area-weighted tilt (degrees) | −35.103 / −0.849 / +15.392 | −19.849 / +4.419 / +32.155 |

Ground is the highest UPVH hub Y minus VO3D parameter 360. This reproduces
`VANILLA_PLATE_GROUND` and both `STANDARD_PLATE_SIZE` pairs. The asymmetric
tilt ranges cover all mounts together. They give no symmetric bracket-only
limit for `rest`.

For bend, keep face triangles with `|nz| > 0.5` after normalization, group
by the sign of the triangle centroid X, and sum area vectors with consistent
winding on each side. The difference between the two `atan2(nx, nz)` angles
measures the turn in the XZ plane used by `rest`. Of 120 front / 130 rear
pairs, 25 / 19 exceed 2° and 4 / 1 exceed 5°. Both medians are 0°.
The maxima are 23.65344° (158 front) and 5.30741° (135 rear). Using the
3D angle between normals instead gives 23.59478° and 5.12548° because
it includes the tilt. The front maximum still gives `BEND_MAX = 0.21`
after halving, taking the tangent and rounding on the search grid.

For a clearance check, remove the plate triangles, rasterize the remaining
part on the 10 mm grid about the plate centre, and walk outward from the
midpoint of each edge. Compare the first cell more than `RECESS_STEP` in
front of the tilted plate plane with the plate edge. Stop at missing surface
or a gap over `OPENING`. Count only opposing wall hits. Total horizontal
clearance was 39 / 236 / 1330 mm on 16 fronts and 28 / 201 / 1073 mm on
93 rears. Vertical clearance was 16 / 44 / 205 mm on 12 fronts and
18 / 60 / 330 mm on 75 rears. These spans include distant bodywork.
The scan uses the existing step and gap thresholds, so it cannot validate
those thresholds independently or determine `POCKET_ROOM`.

The Xbox pass used the 722 cached game/car pairs (552 FM4, 170 FH1,
including both copies of the Miura), `38461568` host-free sizes, LOD 1
after `decals.prepare_body(..., for_plates=True)`, and depth pushes on
each available body LOD. There were 13 front and 13 rear `numberplate`
ends, all FH1, with projected aspects 1.831–2.108. The 66 rear
`numplate` cars include ten with their own plate mesh. The other 56
can use lamp evidence in the pocket search.

| Baseline observation | Front | Rear |
| --- | ---: | ---: |
| Pocket / recess / flat / fallback / omitted | 0 / 86 / 154 / 467 / 2 | 474 / 111 / 30 / 67 / 27 |
| Fallback at tilt limit | 197 | 29 |
| Fallback at bend limit | 38 | 4 |
| Plate at `MIN_FIT` | 11 | 16 |
| At least one LOD at push limit | 25 | 16 |

Across 534 fallbacks, 248 retained full size and 286 used 90%.
The 80% scale is narrower than `MIN_WIDTH` for either standard plate.
The donor path can still reach it. Both ends have badge runs at every
width from 37 through 43 cm. A separate rear ray pass out to the map
edges, retaining the minimum size and side-depth tests, found 18, 4,
7 and 8 floor groups at widths 80, 82, 84 and 86 cm respectively. At
heights 29 through 35 cm the counts were 11, 10, 10, 2, 6, 5 and 5.
Neither series separates recesses from other panels. Clipped tilt and
push values also cannot identify an unconstrained maximum. The previous
unconstrained studies above still apply. No new measurement gives the
fallback weights, surface coverage or flatness tests, window score,
walks, seam tests, search bands or height prior.

The FH4 pass read all 783 stock scenes. `_player_scene` selected 759.
There were 705 rear-only player locators and one player car with both
ends (`AST_DB5Bond_64`). The other two draws belong to the non-player
`pg_flatbedtruck_stories_19`. This accounts for the difference between
706 player cars and 707 cars overall. The 709 draws split into 348 US and
361 EU slabs. Median front-face width × slant height was 302.94 × 150.01 mm
and 520.02 × 109.78 mm respectively, with aspects 1.934–2.021 and
4.063–5.165 after applying player rake. Neither slab size specifies the
width of the panel that surrounds it.

The isolated locator check fed each stock slab into both versions of
`plan_end` without backing triangles, comparing the complete returned
`Plate`. All 709 matched. The locator branch returns before the changed
search with any backing geometry. The same holds for Xbox plate quads.
Front ends never call the rear pocket search. The body pass therefore
covered all 53 player cars without locators, in addition to the Xbox pass.
Those 53 had no rear plate lamps. The rear search selected 9 pockets,
2 recesses, 2 flat faces and 39 fallbacks, omitting one plate. The front
search selected 2 recesses and 47 fallbacks, omitting four. Of the 47 front
and 39 rear fallbacks, 18 / 14 hit the tilt cap and 2 / 6 hit the bend cap.

**Rejected width change.** Letting a nearby lamp override the lateral ray
and width limits moved two FH1 plates. On `AST_DB5Vantage_64` the rays
found an 860 × 230 mm panel around the actual inset. The plate crossed
the lower rim, changed slope from +0.070 to −0.342 and stood 28.3 mm
off the body at the median cell (previously 4.8 mm). On `FIA_595_68`
they found the 840 × 210 mm boot panel, lowering the plate by 31.5 mm
away from its lamp. `FER_Dino246_69` and `SHE_CobraDaytona_65` changed
only the reported walls. See the source, baseline and trial contact sheets
in `out/527/fh1_*.jpg`. The existing width and reach tests stay.

**Pocket sizing.** The four rays bound the usable rectangle. For measured
width and height W, H and the existing total clearances M, N, a plate
of size w, h at uniform scale k must satisfy `k w <= W - M` and
`k h <= H - N`. The largest plate that fits without enlargement has
`k = min(1, (W - M) / w, (H - N) / h)`. The clearances themselves remain
fitted. Window walks can terminate on a seam and have no such confirmed
walls, so their fitted 70% floor stays in `window_search`.

The smallest accepted grid height is 100 mm. After 15 mm clearance it
allows 85 mm. The old 70% floor gave 85.47 mm on a 122.1 mm standard
plate, and would give 161.16 mm on the 230.22 mm bus plate (246),
exceeding even the full opening. Once the initial plate fits, any extra
shrink to avoid an emblem must keep both dimensions at least those of
vanilla 199. Its minimum scale is therefore
`max(0.226 / w, 0.101 / h)`. If the opening already requires a smaller
scale, the algorithm skips that extra shrink.

**Host-free comparison.** Replanned all 722 Xbox records and the nine
FH4 player cars with rear pocket candidates. The other 44 non-locator
players had no rear pocket candidate. Their windows use the same scale
expression as before. The 706 locator cars bypass the rear search.
See `out/527/{angles,scenes,roster,fit}.jsonl`. The body survey used the
plate tool's wheel radius for placement. A build's tyre fit translates
the ground, body and plate together, so compare positions relative to
ground between the two workflows.

Eight 100 mm pockets now hold a 181.208 × 85.000 mm plate in place of
182.210 × 85.470 mm. Centres, angles, surfaces, presence and the
LOD 1 survey's gap, corner, opening, badge and lamp measurements were
identical. `lod_depths` rasterizes again from the rectangle's new origin,
so the per-LOD push can change. No plate moved over 5 mm or turned over
2°. No front or FH4 plate changed. All eight rear and oblique pairs in
`out/527/fit-sheet.jpg` retained the same mount, with no visible misses.

| Source | Car | Largest absolute depth change across LODs (mm) |
| --- | --- | ---: |
| FH1 | BUG_EB110SS_92 | 0.011 |
| FM4 | CHE_BelAir_57 | 0.088 |
| FM4 | FOR_Fairlane_64 | 0.089 |
| FM4 | FOR_MustangMach1_71 | 0.151 |
| FM4 | NIS_SkylineGTR_93 | 4.038 |
| FM4 | NIS_SkylineMinesR32_93 | 4.038 |
| FM4 | POR_31_911GT3RSR_05 | 0.968 |
| FM4 | SUB_77_Impreza_03 | 0.043 |

### First crest of a pocket wall (#527 part 2, confirmed-static)

On the LOD 1 depth map, `pocket_ray` subtracts the floor tilt from each
sample. Smaller residual depth means a greater rise towards the viewer.
Once the ray detects a wall, its first crest ends where the residual first
increases. Equal depths can form a shelf on the way up. A missing sample
or the map edge also ends the wall. The rise is the floor residual minus
the last residual on this contiguous ascent. The map dimension bounds the
walk. `POCKET_GAP` still detects breaks in the floor before a wall.

A rightward ray on FM4 `CHE_CorvetteZR1_70` rises about 5, 44, 30, 30,
30, 38, 79, 99 and 107 mm from the floor. The 14 mm dip after 44 mm
is smaller than the 20 mm floor gap. The old eight-cell lookahead
therefore measured the second ridge at 107 mm. Following the first
ascent gives 44 mm and also allows longer uninterrupted walls to reach
their crest.

Replayed both host-free planners on 170 FH1, 551 FM4 and 759 FH4 player
cars. Separately compared all rear `pockets()` candidates, including those
bypassed by source plates or locators. Each retained its centre, size,
boundary kinds, tilt, paint share, seed count and `usable_pockets` decision.
The existing 200 mm limit on the deeper side wall falls inside both gaps.

| Measurement | Xbox | FH4 |
| --- | ---: | ---: |
| Rear candidates | 562 | 422 |
| Usable before → after | 557 → 557 | 421 → 421 |
| Largest accepted side wall after | 161.74 mm | 164.88 mm |
| Smallest rejected side wall after | 208.18 mm | 286.75 mm |
| Selected rear plates with revised wall reports | 150 | 2 |
| Cars with changed placements | 0/721 | 0/759 |
| Unchanged omissions | 29 | 9 |
| Identical synthesized plate meshes across body LODs | 7,065 | 7,545 |

All 14,610 meshes matched, including vertex and index bytes. The crest
only measures a detected wall. It supplies no physical cutoff for finding
the wall or gap, sizing the pocket or reserving clearance. The window and
fallback thresholds, costs, bracket tilt and LOD push limit still lack
independent bounds. The donor height prior remains a proxy for an unknown
mount height. These rules stay marked under #527.

### Backed rear trim artwork (#1284, confirmed-static)

On FH1 `MAS_MC12Corsa_08`, LOD 1 of `bumperRa` puts the red strip (4 triangles)
and the grille behind it (44 triangles) in one `dsf_trim_art@0.25~misc`
subsection. After #1286 both charts correctly count as textured. The
section/class score therefore lost the boundary between them. Both candidate
positions have complete support and zero badge, lamp and opening overlap.

The z-buffer in `depth_map` records the nearest triangle, breaking ties in
source order. For a fully supported rear fallback window of one section and
class, check whether all winners belong to one artwork subsection. Group its
triangles by connected position and UV0 with `trim_art.uv_charts` before
restricting them to the rear. Rasterize each prospective backing chart on
the same grid. One **visible** chart must have finite, strictly greater depth
at every cell won by any other chart. Adjacent UV islands, equal depths and
partial backing fail this test. Only then use the largest chart's cell count
in the existing mixed fraction. The feature masks, fitted weights (#527),
size choices and search order stay unchanged.

The old winning window at 554.564 mm has 140 strip cells out of 364 in
`_in_bounds_window`. The grille is 4.131–4.392 mm behind those cells. The
mixed fraction rises from zero to 140/364, adding 0.03846 to the cost.
The window 50 mm higher stays on the grille alone. This predicts a move to
604.564 mm with the same 260.3 × 122.1 mm plate. Counting only cell centres
inside the actual rectangle (`_plate_cells`) gives 130/338 strip cells
before and 0/338 after. The median face gap falls from 4.72 to 3.32 mm.

Host-free comparison against `757e5d32` on 721 Xbox and 759 FH4 stock cars
changed this rear plate alone. FM4 `FER_330P4_67` retains its UV seam and
`CHE_3_CorvetteC5R_04` retains its fallback. All three match with native
depth rasterization and with `DSFFORZA_NO_ACCEL=1`. Paired builds also kept
FH1 `AST_DBR1_58` and FH4 `MAZ_RX7_97` byte-identical at the vehicle chunk
level. The MC12 rear day render changed zero pixels outside the two plate
silhouettes at 1792 × 1008. See `out/1284/` for the survey and render diff.

### Excluding unbacked openings from fallback `mixed` (#1297, confirmed-static)

After #508 Part 3 (#1295) replaced `trim_art.seen_from_outside`'s 2 cm depth-buffer slack
with exact BVH ray occlusion, FM4 `CHE_CamaroZ28_70`'s host-free front fallback plate moved
off the grille onto the shallow lower chin valance (`y = 0.3338 m`), leaving its bottom
edge overhanging unbacked air (`12.1%` depth-map opening, `14.1%` direct LOD-1 mesh-ray
unbacked within `OPENING = 100 mm`, `0%` bottom-edge backed).

- **Root cause (`fallback_height`):** `face_cells(dm)` accepts every surface within `0.30 m`
  of the frontmost centre surface, so recessed underbody/air-dam geometry `100..300 mm`
  behind a shallow chin valance still belongs to `ok` and often shares the valance's own
  `(section, class)` (`bumperFa`, paint). `mixed` previously took
  `1 - max(bincount(sec_cls[r, c_][ok])) / ok.sum()`, rewarding unbacked air/recesses
  `> OPENING` with `mixed = 0.0` (cost `GAP_COST * 0.10 = 0.20` per overhanging cell vs
  `GAP_COST * 0.08 + MIX_COST * 1 = 0.26` for a backed recessed grille of a different class).
- **Parameter-free fix (`_backed_window_mask`, zero new constants/thresholds/weights):**
  Using `(tilt, bend, nearest, gaps) = rest(dm, r, c_, (0.0, y), rest_mask)` already
  computed in `fallback_height` and the exact rested-plane opening test already used by
  `_rest_fallback` (`pr, pc = _plate_cells(dm, (0.0, y), size)`,
  `plane = (nearest - PROUD) + tilt * (y_of - y) + bend * |s_of|`,
  `p_open = ~isfinite(p_win) | (p_win - plane > OPENING)`), unbacked inside-plate cells are
  excluded from `ok_backed` when counting the dominant `(sec, cls)` bucket (retaining
  `float(ok.sum())` in the denominator, and setting `mixed = 1.0` when `ok_backed` is
  empty). `dm.art.mixed(...)`, `cover`, `gap`, `hide`, `_rest_fallback`, and all constants
  stay untouched.
- **1,480-car host-free replay (`ca94d153` vs fix, 721 Xbox + 759 FH4 player cars, 0 errors,
  0 native-vs-software accel mismatches):**
  - **51 plates change** across 51 cars (**0 drops**, **0 lamp regressions**).
  - **`fm4/CHE_CamaroZ28_70` front:** moves `+2.0 cm` (`y = 0.3338 -> 0.3538 m`), depth-map
    opening `12.1% -> 0.0%`, direct LOD-1 mesh-ray unbacked `14.1% -> 0.0%`, bottom-edge
    backed `0% -> 100%`.
  - **Key wins:** `fh4/QDA_VTech_77` front recovers a flush front plate (`none -> host`,
    `4.9 mm` median gap, `0.0%` unbacked, `100%` bottom-edge backed); `fh1/CHE_CorvetteStingray_67`
    (`+3.0 cm`, open `18.2% -> 0.0%`), `fh4/ALF_33Stradale_68` (`+1.0 cm`, open `8.3% -> 0.0%`,
    bottom `0% -> 100%`), `fh4`/`fm4` `DOD_ViperSRT10ACR_08` (`+8.0 cm`, open `19.2% -> 3.0%..3.2%`),
    `fh4/PAG_ZondaR_10` rear (`+33.0 cm`, open `45.5% -> 36.4%`, gap `44.9 -> 33.0 mm`),
    `fm4/NIS_32_R390GT1_98` rear (`-1.0 cm`, open `26.9% -> 14.4%`, gap `79.4 -> 76.9 mm`),
    `fm4/AUD_2_R10_08` & `AUD_14_R10_10` (`+10.0 cm`), `fh4/NIS_R390_98` (`+11.0 cm`).
  - **Controls unchanged:** `fh1/MAS_MC12Corsa_08` rear (`y = 0.6046 m`), `fm4/NIS_Micra_11`
    (front & rear), `fh1/FOR_GT40_66` (front & rear).
  - **Full 51-plate visual contact-sheet review — misses / trade-offs:**
    - `fm4/DET_Pantera_71` front (`-15.0 cm`): eliminates `45.5%` unbacked nose overhang
      (`open 45.5% -> 0.0%`, `gap 44.0 -> 27.5 mm`) but covers the small lower grille crest
      (`badge 0.0% -> 8.3%`).
    - `fh4/FER_F12_13` front (`+27.0 cm`): eliminates `38.5%` lower-splitter overhang
      (`open 38.5% -> 0.0%`) but clips the bottom of the small yellow hood crest
      (`badge 0.0% -> 3.6%`, `gap 20.7 -> 35.6 mm`).
    - `fh1/MAS_MC12Corsa_08` front (`-14.0 cm`): eliminates `31.1%` nose overhang
      (`open 31.1% -> 0.0%`, `gap 57.1 -> 32.3 mm`) but clips the bottom tip of the small
      nose emblem (`badge 0.0% -> 4.5%`; main grille trident clear, rear untouched).
    - `fh4/FER_Dino246_69` front (`-24.0 cm`): uncovers the Dino nose badge
      (`badge 5.3% -> 0.0%`), trading for lower chin overhang (`open 15.4% -> 27.3%`,
      `bot 100% -> 0%`, `gap 12.1 -> 40.3 mm`).
    - `fh1/LOT_2Eleven_09` rear (`none -> host`): recovers rear plate centered between
      taillights above Lotus lettering (`open 0.0%`, `bot 100%`, `badge 0.0%`), standing
      `93.0 mm` proud of the recessed rear mesh just inside `OPENING = 100 mm`.
    - Minor mixed/recessed shifts: `fm4/FER_330P4_67` (`-12.0 cm`, `open 29.9% -> 0.0%`,
      `gap 13.1 -> 62.4 mm`), `fm4/MAZ_16_B09_{09,10}` (`-10.0 cm`, `open 37.1% -> 0.0%`,
      `gap 44.1 -> 70.3 mm`), `fh4/PAG_ZondaCinque_09` & `fm4/PAG_ZondaCinque_09` (`-1.0 cm`,
      `open 7.1% -> 9.5%`, `gap -1 mm`).
- **Paired builds & `render_compare diff`:**
  - *Xbox (`CHE_CamaroZ28_70@fm4`, `DET_Pantera_71@fm4`, `LOT_2Eleven_09@fh1`,
    `MAS_MC12Corsa_08@fh1`, `NIS_Micra_11@fm4`):* 5/5 lint ok; `NIS_Micra_11.chnk`
    byte-identical (`sha256: 02c33323...`); `render_compare diff` shows 4 changed cars
    (strictly in their moved plate end — `MAS_MC12Corsa_08` rear unchanged), 1 unchanged.
  - *FH4 (`QDA_VTech_77`, `ALF_33Stradale_68`, `FER_F12_13`, `FER_Dino246_69`):* 4/4 build
    and lint `0 problem(s)`, verified visually in physical `car_render` before/after views.

### Rear pockets moulded in textured trim (#1306, confirmed-static)

FH1 `FOR_SVTRaptor_12` carries its bed and step bumper in `winga`. Compare
the retail `nodamage` and `Combo_Colors.Sequence = 1` `nodamagestripe`
sheets with the same LOD 1 body and `decals.prepare_body(..., for_plates=True)`.
The `stripe_badge` triangles are present in both. Removing them from the
stock planning body changes no depth, class or feature in the central
50 cm. With both sheets the entire rear depth, section and feature maps
match, including `FEAT_WING` across the pocket. Only class changes,
from trim (2) to textured (4) at 2,149 cells.

The 460-triangle `plastic2` source chart spans x 1007.658–1008.151,
y 7.908–7.971 in the 1024² base sheet. In `trim_art.classify_charts`,
1,374 samples evaluate to RGB (13,12,13) on both sheets. The other 466
change from (13,13,13) to (10,10,10). The plain chart rounds to one
RGB565 cell (2,3,2). The stock chart also needs (1,2,1), so its visible
floor becomes `dsf_trim_art~plastic2` instead of `dsf_trim_grey~plastic2`.
All 312 cells under the plate lose their mounting class. The centre-line
class test in `pockets` rejects all 12 seed rows before measuring a wall.
Neither sheet has hidden badge or lamp cells there. Both yield the same
tailgate window when searched independently (0.9 mm RMS, 36% border).
Neither reaches `fallback_height`. Forcing it with the rounded 0.891 m
prior gives the same 0.2 rounded cover, 1/3 mixed and 75% wing obstruction
on both sheets, with zero calls to `dm.art.mixed`.

**Rule.** For a textured seed, the visible winners along all four rays
must belong to one connected position/UV0 chart of one source
`BASE_RGB_TRIMS` subsection. Include the first raised cell of each wall
and stop before a gap. This identifies a floor turning up into its own
walls, excluding separate inserts even when their section and technique
match. Use the unsliced subsection for connectivity as in #1284. Refit
the tilt over the exact plate cells when one such chart covers them all.
The window and fallback searches keep the textured class. No change to
the drawn trim, plate size, thresholds or ranking.

**Replay.** Compared full host-free `Plate` records including all LOD
depths against `03e42d6d` on 170 FH1, 551 FM4 and 759 FH4 player cars.
Also ran the rear rays with source plates and locators bypassed. Of 275
textured rows reaching the chart check on 43 Xbox cars, 255 cross
subsections or leave the artwork and two cross UV charts. The other 18
form the two pockets below. FH4 has 1,570 such rows on 193 cars, none
with continuous source trim provenance. Candidate counts change from
550 to 552 on Xbox and stay at 423 on FH4.

| Changed rear plate | Height above ground (mm) | Opening (mm) | Seed rows | Median face gap (mm) |
| --- | --- | --- | --- | --- |
| FH1 FOR_SVTRaptor_12 | recess 940.00 → pocket 718.55 | 420 × 160 | 8 | 4.65 → 3.25 |
| FM4 MAZ_Mazdaspeed3_09 | fallback 470.97 → pocket 438.55 | 600 × 200 | 10 | 3.22 → 3.84 |

The Raptor's four excluded upper rows reach a different right-hand
trim surface. The median seed now reports a 99 mm right wall instead
of plain's 135 mm. Centre, size, slope and all LOD depths match plain.
The FH4 Raptor's independent stock slab centre is at 722.84 mm.
Both changed plates have complete support and zero badge/lamp overlap.
There were no other changes or errors. Native and software plans match
on both cars, the three build controls and the FH4 Raptor and Sport quattro.

In paired builds of these two cars plus FH1 `AUD_SportQuattro_83`,
FH1 `MAS_MC12Corsa_08` and FM4 `DOD_ChallengerSRT8_09`, the controls
retain identical drawn data. Rear and rear three-quarter day renders
at 1792 × 1008 show the Raptor inside the step with the bed graphic
intact and the Mazda centred clear of the upper lip. Zero pixels changed
outside the two plate silhouettes in each view. See `out/trace.log`,
`out/{audit,final,software}.jsonl` and `out/rc/1306/`.

### Preferring solid mounting surfaces over grilles (#1367, confirmed-static)

Player report #1367 reported that FM4 `CHR_300_12` (2012 Chrysler 300 SRT8,
FM4 May Top Gear Car Pack) placed its front licence plate in the middle of
the black upper grille (`y = 0.583 m`, `dy = +19 cm` above `prior_y = 0.393 m`)
instead of the 10 cm tall painted front bumper bar right below it
(`y = 0.405..0.505 m`, `d = -2.448 m`, protruding `5.3..10.5 cm` ahead of the
grille).

- **Root cause (`window_search` & `fallback_height`):** `plates.py` defines
  solid mounting faces as `SURFACE_CLASSES = (1, 2)` (paint, solid trim,
  chrome) and marks grilles (`FEAT_GRILLE`: `grille1*`, `grille2*`,
  `dsf_trim_detail`) as non-mounting faces (*"a plate may cross one on a
  bracket, as on the real cars, but a grille is no mounting face"*). Two
  places contradicted that rule:
  1. `window_search` accepted `((dm.cls == 1) | (dm.cls == 2))` without
     excluding `FEAT_GRILLE`, so Forza's `grille1`/`grille2` meshes (which
     classify as `TRIM`, `cls = 2`, `feat = FEAT_GRILLE`) qualified as
     recess/flat mounting faces (e.g. `fm4/BEN_PMContinental_11` upper
     Bentley grille `recess` at `y = 0.790 m`).
  2. `fallback_height` computed `mixed` over all backed `face_cells`
     (`sc_ok = sec_cls[r, c_][ok_backed]`), rewarding flat textured grille
     sheets (`cls = 4`, e.g. `CHR_300_12`'s `dsf_trim_art@0.75~plastic2`
     upper grille: `gap = 0.9 mm`, `mixed = 0.00`, `cost = 0.0209`) over
     curved or narrow solid painted/chrome bumper bars (`CHR_300_12` bumper
     at `y = 0.453 m`, `k = 0.9`: `gap = 4.5 mm`, `mixed = 0.17` across
     paint + trim bevel, `cost = 0.0367`).
- **Derived, parameter-free fix (`_mounting_surface_mask` & `_unbacked_fraction`,
  zero new constants/weights/thresholds):**
  1. Define `_mounting_surface_mask(dm) = np.isin(dm.cls, SURFACE_CLASSES) & (dm.feat != FEAT_GRILLE)`.
     `window_search` uses `all_surf = _mounting_surface_mask(dm) & np.isfinite(dm.depth)`
     (and reuses `all_surf[i, j]` in its coplanar walk `on()`), leaving
     `FEAT_WING` untouched so `FOR_SVTRaptor_12` and `JEE_Wrangler_12`
     stay intact.
  2. In `fallback_height`, distinguish front air intakes/grilles from rear
     textured trim panels (consistent with `POCKET_ENDS = ("rear",)` and
     `_RearArt` `#1284`): on the front, `mount = _mounting_surface_mask(dm)`;
     on the rear, `mount = dm.feat != FEAT_GRILLE` (preserving rear
     `dsf_trim_art` panels such as `#1284`'s `MAS_MC12Corsa_08`,
     `LOT_2Eleven_09`, and `BMW_98_325iFD_89` while still excluding
     `FEAT_GRILLE` meshes).
  3. Keep unbacked air (`> OPENING` behind the rested plane, `#1297`)
     strictly more costly than a backed grille/textured face by adding
     `unbacked_ok = 1.0 - ok_backed.sum() / ok.sum()` to the existing
     `MIX_COST` term (`MIX_COST * (mixed + unbacked_ok)`), so a partially
     floating paint lip cannot outrank a backed grille (`AUD_TTRS_10`,
     `DET_Pantera_71`).
  4. Share `_unbacked_fraction(...)` between `fallback_height` and
     `_rest_fallback`, and rank `(round(cover, 1), unbacked < UNBACKED_DROP, -(cost + HIDE_COST * hide))`
     so a candidate that `_rest_fallback` would drop (`>= UNBACKED_DROP`)
     never beats a backed candidate at the same `cover` (`QDA_VTech_77`
     front, `BMW_98_325iFD_89` rear, `MAS_GranSport_06` front), while
     preserving `#277` LMP drops (`round(cover, 1)` stays primary) and
     `HIDE_COST * hide` badge/lamp clearance.
- **1,481-car host-free replay (`5cbda24f` vs fix, 722 Xbox + 759 FH4 player
  cars, 0 errors, 0 drops; native-vs-software accel parity verified):**
  - *Xbox (722 cars: 173 FH1 + 549 FM4):* **200 front + 16 rear = 216**
    plates change (**0 drops**, **+1 recovery**: `fm4/MAS_GranSport_06`
    front `none -> host` at `y = 0.563 m`, `0.0%` unbacked, `82%` solid).
    Mean front solid mounting coverage rises `69.3% -> 88.8%` (`+19.5 pp`).
    Rear `badge > 2%` stays `2 -> 2` with `0` rear unbacked regressions
    (`fh1/MAS_MC12Corsa_08` `#1284` exact `y = 0.6046 m`, `fh1/LOT_2Eleven_09`
    exact `y = 0.6892 m`; all 12 `FEAT_GRILLE` rear changes move onto
    `91..100%` solid bumpers with `0.0%` unbacked, and the 4 rear `unbacked_ok`
    shifts on `PEU_908`/`POR_26_GT1_98`/`PAG_ZondaR_10` all reduce unbacked
    area). Notable fixes: `fm4/CHR_300_12` (`y = 0.583 -> 0.453 m`,
    `solid 0% -> 100%`, `gap 4.2 mm`), `fm4/BEN_PMContinental_11`
    (`recess 0.790 -> host 0.519 m`), `fh1/BMW_M3E92_08` (`0.311 -> 0.451 m`),
    `fm4/CHE_CamaroZ28_69` (`0.651 -> 0.401 m`), `fh1/DOD_ChargerSRT8_12`
    (`0.332 -> 0.462 m`), `fm4/CAD_CTSV_09`, `fm4/MER_C63AMG_10`,
    `fm4/DET_Pantera_71` (`0.0%` unbacked, badge `8.3% -> 7.6%`), plus rear
    grille-to-bumper fixes on `fh1/FER_F40_87`, `fh1/FER_California_09`,
    `fm4/FER_F430_04`, `fm4/VIP_91_Viper_13`.
  - *FH4 (759 player cars, `nice -n 19` on `ocean`):* **232 front + 1 rear =
    233** plates change (**0 drops**, **0 recoveries**, `badge > 2%` stays
    `0 -> 0` on both ends). Mean front solid mounting coverage rises
    `54.1% -> 70.8%` (`+16.7 pp`). `QDA_VTech_77` front (`y = 0.3646 m`,
    `0.0%` open), `BMW_98_325iFD_89` rear (`y = 0.3022 m`, `0.0%` open), and
    `AUD_TTRS_10` front (`y = 0.5618 m`, `23.9%` open) all stay cleanly
    placed; `BMW_98_325iFD_89` front improves (`0% -> 82%` solid) and the
    sole rear change (`MAS_8CTF_39`) improves (`open 8.3% -> 6.1%`).
  - *Reviewed misses / trade-offs (contact sheets in `out/issue1367/`):*
    - Xbox front badge trade-offs (`badge > 2%`: `5 -> 8`, `+3` including
      recovered `MAS_GranSport_06`): `fm4/MCL_F1_93` moves from `18.2%`
      bottom-lip overhang (`y = 0.191`, `gap 41.5 mm`) to flush nose
      (`y = 0.251`, `0.0%` unbacked, `gap 11.5 mm`, clipping the nose badge
      `10.3%`), `fh1/RAD_SR8LM_10` moves from `28.0%` chin overhang
      (`y = 0.163`) to `y = 0.203` (`0.8%` unbacked, badge `4.5%`), and
      recovered `fm4/MAS_GranSport_06` clips the top tip of its trident
      (`4.5%`).
    - Xbox front minor placement misses: `fm4/BMW_M3GTR_05` (kidney slats),
      `fh1/BMW_M5_12` & `fm4/BMW_M5Design_12` (`open 12.2%`, touching kidney
      bottom), `fm4/FOR_Coupe_40` / `fm4/EAG_Talon_98` / `fm4/ALF_GTV6_86` /
      `fh1/MAZ_MX5SL_10` (`open 9.1%` along bumper edge while moving from
      `0..17%` grille onto `82..92%` solid bumper), `fm4/SHE_Series1_99`
      (`open 5.3%`, lower lip).
    - Xbox rear: `fm4/CHE_CorvetteGrandSport_96` (factory recess backing
      classified `dsf_trim_detail`, moved to lower bumper), `fm4/TOY_MRS_02`
      (lower lip), `fh1/FER_F430Scuderia_07` (narrow upper lip `gap 15 mm`).
    - FH4 front: `FOR_Transit_65` (bumper classifies `cls = 4`, moved onto
      bonnet `y = 0.925`, `open 20.1%`), `BMW_M3GTR_05` (lower chin lip
      `open 18.2%`), `FOR_GT40_64` & `AH_3000_65` (`open 18.2%`), plus
      textured-bumper classics (`CHE_NovaSS_69`, `TOY_Sprinter_85`,
      `ROV_SD1_84`, `MER_Unimog_17`) shifting onto the solid nose above the
      bumper.
- **Paired 6-car `port_batch` & `render_compare diff` (`out/rc/plates-1367`):**
  All 6 cars build and pass lint (`6/6 ok`), and native vs software accel
  plans match identically on all 6 (and on all 6 additional regression
  controls including `MAS_MC12Corsa_08` and `LOT_2Eleven_09`). All 4 changed
  cars (`CHR_300_12`, `BEN_PMContinental_11`, `BMW_M3E92_08`,
  `CHE_CamaroZ28_69`) differ strictly inside the front plate region (`100%`
  of changed pixels in `plates`, 0 new findings); both controls (`CHR_300C_08`,
  `BMW_M3E30_91`) are byte-identical at `.chnk` level.

### Left fitted or unknown, with their issues

| Rule | Value | Class | Why it stays | Issue |
| --- | --- | --- | --- | --- |
| Fallback costs (`fallback_height`): `GAP_COST`, `HIDE_COST`, `HIDE_STEP` / `HIDE_NONE`, `MIX_COST`, `SHRINK_COST`, 0.1 x distance from prior, `FALLBACK_SCALES` | 2, 1, 0.02 / 0.005, 0.1, 0.05, 0.1, (1, 0.9, 0.8) | fitted | weights of a sum set on named cars (Delta S4, Cougar Eliminator, Evora) | #527 |
| `LAMP_MARGIN`, `EMBLEM_AREA`, `BADGE_BAND`, `OPENING`, `face_cells`' 0.3 m | 2 cm, 15%, 0.4 m, 0.1 m, 0.3 m | fitted | continuous 721-car distributions, no clean physical gap | #527 |
| `rest`: `BRACKET_TILT` | 0.25 | fitted | hit by 183/443 front and 28/73 rear fallbacks; not vanilla's tilt limit | #527 |
| Window search: `FLAT_RMS`, `COPLANAR`, `RECESS_STEP`, 97% cover, 30% recess border, ±4-cell offsets, score `proud - 0.5 abs(dy) - 2 abs(s)`, `PRIOR_BAND`, `WIDE_BAND`, `FLAT_BAND`, walks (45 / 25 cells, 2 / 1.5 cm margins), 0.75 / 0.6 seam tests, `WINDOW_MIN_FIT` | | fitted | set on the 40 test-drive cars and Skyline R32, RS2, Mazda 2 | #527 |
| Pockets: `POCKET_RISE`, `POCKET_GAP`, upper bounds of `POCKET_WIDTH` and `POCKET_HEIGHT`, `POCKET_ROOM` | 3, 2 cm, 0.80 / 0.32 m, (2, 1.5) cm | fitted | smooth 721-car distributions above 0.80 / 0.32 m | #527 |
| Height prior (`plan`) | host plate's share of host body box mapped onto Forza body box | fitted | vanilla geometry as prior for Forza plate location (replaced by rear plate lamp when present) | #527 |
| `LOD_PUSH_LIMIT` | 8 cm | unknown | LOD 3 max 4.27 cm across 721 cars; LOD 5 tail smooth to 21.2 cm | #527 |

### Derived or choice (kept)

- **Vanilla parts:** `PLATE_UV` (exact face rect in `host_plates`, eliminating `DEFAULT_SIZE`),
  `SHARED_ATLAS_MATERIALS`, host plate presence/size, orientation, winding, material, panel
  and crush (`plate_section`, `damage.section_rule`), `VANILLA_MIN_PLATE` (0.226 x 0.101 m),
  `VANILLA_PLATE_GROUND` (0.1186..1.5514 m, sid 142 bottom / sid 167 top; #527, #878),
  `POCKET_OFF_CENTRE` (`VANILLA_MIN_PLATE[0] / 2` = 0.113 m; #527), `MIN_WIDTH` (0.23 m),
  `PROUD` (3 mm), `PLATE_AO` (~0.5), `FACE_DOWN` and `MAX_TILT` (vanilla tilts; host tilt
  where lower), `BEND_MAX` (0.21, vanilla 158's per-half bend).
- **Forza data:** `numberplate` quads and their exact size (`FORZA_PLATE_TECHNIQUES`),
  FH4 stock `Plate` base-slab locators (`SceneInputs.plate_locators`, `EU_PLATE_ASPECT = 3.0`
  empty `2.021..4.063` gap, `LOCATOR_FLAT_DEFLECTION = 1 mm`, LOD-1 body depth snap + bone
  fallback, `dsf_trim_art~numplate` lamp cue wiring),
  `numplate` plate lamps (`plate_lamps`, `lamp_aim`, `lamp_height`, `LAMP_AIM_MIN = 0.2`),
  technique classes (`CLASS`, `feature`), `pocket_ray()` preserving 3D `dsf_trim_art` walls
  and gaps while keeping `dsf_trim_art` out of `SURFACE_CLASSES` (#527).
- **Roster-surveyed choices:** `POCKET_DEEP` 0.2 m (#445), `POCKET_ENDS` rear only (#408),
  `LAMP_REACH` (0.025, 0.05) m (#527, midpoint of measured 721-car gap),
  `POCKET_EMBLEM_DROP` 0.10 (#446, midpoint of measured 721-car gap), `choose_pocket()` flat
  centre-line floor row count (`p.seeds`, 57/57 multi-pocket rears across 721 cars; #446,
  #527), exact inside-plate pocket cells (`_plate_cells`), lamp-lit pocket first, `FEAT_WING`
  + `FEAT_EXHAUST` excluded from fallback `face_cells` and obstruction drop `LAMP_DROP = 0.10`
  (`lamp | wing | exhaust`, empty `5.3%..10.4%` gap; #277), `UNBACKED_DROP = 0.50`
  majority-backed fallback rule (empty `20.0%..50.0%` rear road-car margin, `47.0%..63.6%`
  front gap; #277), in-bounds depth-map / ground-clearance check (`_in_bounds_window`,
  unclamped cell denominator in `_rest_fallback`; #878).
- **Numeric / tooling:** `PX` 1 cm, `DEPTH_CHUNK`, `POCKET_REACH`, `POCKET_MERGE`, depth-map
  range, `half_width` 0.9 m; `plates_survey` (`NEAR` 5 cm, flags).

## Open

1. **In-game checks:** z-fighting in recesses (3 mm proud) and plates detaching with bumpers.
2. **Host paint tint:** plates use `GLOBAL_Chassis`, same as vanilla; odd host palettes
   assumed harmless, unchecked.
3. **Floating fallbacks (Part of #277):** All 6 rear wing/exhaust fallback mounts (`905 Evo`,
   `Furai`, `R8`, `R18`, `Speed 8`, `Sauber C9`) and 19 open-diffuser / open-nose race
   prototypes (`BMW V12 LMR`, `333 SP`, `AMR Lola`, `R10`, `R15`, `FLM09`, `787B`, `Zonda R`,
   `GT-One`, etc.) now drop their unmountable plate (`32 -> 11` rear and `44 -> 43` front
   floating host fallbacks across 721 cars). Remaining open items: 4 prototype rears with
   `< 50%` unbacked (`908` x2, `R390 GT1`, `CAD_6_LMP_02`), road-car rears trading gap for
   emblem/lamp clearance (`2-Eleven`, `Zonda C12`), and curved/grille front brackets (matching
   vanilla DSF's own front brackets up to 50% opening / 85 mm gap).
4. **Plate lamps (`numplate`):** stay trim; vanilla has no plate lamp light entries.
5. **Plate sizing:** follows host (0.25..0.37 m wide) rather than a fixed 0.26 x 0.122 m.
