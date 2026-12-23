# Render comparison: every port against Forza's own look

Updated: 2026-12-15

`dsff render_compare` (`src/dsfforza/harness/render_compare.py`, `render_match.py`,
`forza_render.py`, `render_diff.py`, `render_sheet.py`; the renderer
`src/dsfforza/game/car_render.py`) renders every car of a build as the game draws it,
next to a reference render of the same Forza car with Forza's own materials, at the
same cameras, and scores the difference per region (lamps, trims, plates, body...).
It finds conversion problems roster-wide, offline, before players see them; its
before/after mode lists every car a converter change touches and how.

```powershell
uv run dsff render_compare run --build out\build --out out\rc\master --jobs 4 --entries exterior,interior,full --keep
uv run dsff render_compare sheet out\rc\master [--top 80]       # out\rc\master\sheet.html
uv run dsff render_compare rescore out\rc\master                 # new limits on stored renders (--keep)
uv run dsff render_compare diff --before out\build --after <pr>\out\build --out out\rc\pr --jobs 2
c\pr --jobs 2
uv run dsff render_compare thumbnail --build out\build --cars BMW_X6M_10 --out out\rc\thumbs
```

A build folder is what `port_batch build` writes: `dngvehicles.sp`, `batch-report.json`
(the cars and their spool IDs) and `work/<media>.json` (each car's converter report: the
placement, the LODs drawn, the cockpit eye). Nothing else of the build is needed, and
nothing is written outside `--out`. Evidence tags as elsewhere (`dngvehicles.md`).

A build that wrote no `dngvehicles.sp` (a packages build past 4 GiB, or `--no-archive`;
`batch.md`, "Builds past 4 GiB") is read from its merge plan, `dngvehicles.plan.json`, and
`work/<media>.chnk` (a chunk path of the staging folder `dsff install` renamed is looked up
in `work/`). `diff` digests every car from the plan in memory (`port_batch.merged_view`: the
entries the archive would hold), and both commands draw the cars they render from archives
of the vanilla one plus those cars (`port_batch.Shards`, as the pack step's garage renders),
written to `--out` (`shards*/`) and removed afterwards (`render_compare.BuildArchives`).
Checked on the 8200cfa release build (721 cars, no archive) against `out/storetest` (the
same first 4 cars and IDs, with an archive): `diff` 0 changed, 4 unchanged; `run` on
BMW_M3E30_91 and MAZ_RX7_97 gives the same metrics from either.

## What is rendered

Per car, the entries the game draws (`car_render.load_scene(..., entry=, physical=True)`):

| Entry | What | Views |
| --- | --- | --- |
| clean exterior (kind 2) | the player's car, its wheel part on every hub, the interior entry through the glass | `front3q`, `rear3q`, `side`, `front`, `rear` |
| full entry (kind 0), LOD mask 4 | traffic's nearest LOD: part 0 and the wheel parts (the damage panel parts repeat part 0) | `full-front3q`, `full-rear3q` |
| interior (kind 1) | with its glass and needles, from the driver's eye | `cockpit` |

`front3q` is the garage picture's camera (yaw 36.5, pitch 13); `front` and `rear` frame
the last 0.75 m of each end, nearly straight on (yaw 12 and 168), where the lamps are
scored at the highest resolution; `side` is for body, trims and wheels only. The cockpit
camera is the converter's eye (`cockpit.eye` in the report, raised by `camera_rise` as
DSF's camera is), looking ahead and 11 degrees down, 75 degrees wide. 800 x 450 by
default.

Three lights (`car_render.Lighting`): `day` (the garage picture's studio, lamps off, the
garage tone), `day_lit` (the same light with the running lights on, Lua mask 4, as every
car drives in free roam) and `dark` (the story's darkest mood, LastChapter: the sun at 7%,
ambient 1.4 times ClearDay's, reflections at half; running lights only). DSF has no night
in free roam, so `day_lit` is the look players see; `dark` is a secondary check. The lit
modes draw the lamps as the game does (`dsf_lamp_rgb`: vehColourBoost 5 x the colour
table x the type's level, `lights.lamp_level`) and show the frame through the game's tone
map and colour grade (`car_render.display`: Reinhard with ClearDay's e 1.7 and white 5;
LastChapter's e 1 and white 2), so a glow value is the game's linear light
(research/lights-re.md). The `day` scores keep the garage tone.

## Our side: the built entry with its own materials

`load_scene(physical=True)` keeps the garage picture's loader and geometry and shades
each material as its DSF program does (`car_render.dsf_shading`; the programs are the
vanilla ones disassembled in `forza-materials.md`, "Gloss"):

| Program | Materials | Terms beyond light x texel |
| --- | --- | --- |
| `paint` | shared paint | palette entry 0 as stored (colour 2 to 3 by the stored fresnel power and bias), and the paint program's clear coat (`paint-re.md`): DSF_SPECULAR x tex.G x ((R.L)^1500 + `g_hSecondSpecularIntensity` x (R.L)^`g_hSecondSpecularPower` x A) + env x sat(tex.G x max(0.025, (1 - N.V)^`g_hCustomFresnelPower` - 0.5) x `g_hCustomReflectionAmount` x 3) |
| `trim` | `GLOBAL_Chassis_Simple(_LOD1)` | 0.01 x tex.G x (R.V)^7.5 |
| `chrome` | the shared chrome | tex.G x (R.V)^150 + env x tex.G at every angle (texel R as the grey) |
| `tyre` | `GLOBAL_Tyre` | tex.G x (R.V)^30 + env x tex.G x 0.5 x max(0.2, 1 - N.V) |
| `chassis` | `<car>_Chassis`, the interior's | 0.03 x tex.a x (R.V)^24 |
| `lights`, `gloss` | `<car>_Lights` and its gloss copies (`dsf_materials.GlossMaterial`) | the MACO's own `g_hSpecularIntensity`, `g_hSpecularPower`, `g_hReflectionAmount` and Fresnel; glow tex.a x the lamp's colour |
| `glass` | window glass | as the garage picture's |

A copy whose `g_hSpecularIntensity` is under 0.5 is a gloss copy, else the host's Lights
material. Every triangle's lamp is vertex semantic 9 byte 2 (light id + 1) looked up in
the full entry's UPVH light table (`car_render.light_table`): its type (flags b3) and
colour (b2). A lamp glows by `texel.a x colour x level`, the level DSF's for the type with
the lamps that are on (`car_render.lamp_level`, from `lights.md` "How a lamp lights":
the type's brightness over a 0x01 head lamp's 2; the combined types 0x18..0x1C at 0.2
with the running lights alone, 1 when braking; 0x1D at 10). The cabin's own light bytes
are not lamps of the outside and are dropped in the exterior views.

Specular is Phong, `(R.L)^power`, as both games have it. Besides the garage picture's key
light from the camera's upper left, the comparison renders have a sun beyond the car,
25 degrees up, specular only (`SUN_POWER`): the light that put the Camaro ZL1 12's cream
band on its splitter (#176) when the sun was ahead of the camera.

The original renderer split kept the garage picture on `physical=False`.
Three cars produced identical pixels before and after splitting `render()`
into `rasterize()` and `shade()`. The build fingerprints also matched.

## The Forza reference

`forza_render.body_scene` draws the main carbin's vanilla body sections at the LOD the
converter drew the entry from (`lods` in the report: the exterior from LOD 1, the full
entry's mask 4 from LOD 3), turned and moved into DSF space by the conversion's own
`Placement(dy, dz)` (`placement` in the report; `render_match.register` finds it from the
geometry for a build without reports), the pop-up lamps lowered as the converter has
them. The Forza wheel model sits on the built car's rest hubs, sized per axle as the
converter sizes it (`front_fit`, `rear_fit`, `tyre_centre`). The reference sees our cabin
through its windows (the same triangles: the cabin never differs). The paint is the
built car's palette entry 0 in both renders, drawn by DSF's paint program, so paint
conversion isn't what is compared; a `diff` of two builds shows which way a paint change
moves the game's paint (#291). The garage pictures keep their own model
(`car_render.picture_paint`: the most colourful entry, low fresnel powers raised to 2).

Each subsection is drawn as Forza's shaders draw its technique, from what is decoded of
them (`forza-materials.md`, `lights.md` "Lamp glass", "Lamp covers drawn as window
glass"):

| Technique | Drawn as |
| --- | --- |
| paint (`body`...) | texel x alpha + paint x (1 - alpha), the paint as ours draws it (the shared atlas's paint texel is (255, 198, 255): the albedo is the palette colour, #373), so a correct body matches |
| paint-shader trims (`misc`, `plastic2`...) | the same blend on their texels; trims' texel x `texel_scale` (PristinePaintScale or PaintScale) |
| trims, badges, emblems | `forza_materials.gloss_params` (the car's ShaderSettings.xml over Normal.xml's defaults): SpecularAmount x SpecularColor, SpecularPower, CubeScale x FresnelScalar with FresnelIndex's F0; alpha-tested ones (`ALPHA_TESTED`) cut at 128 |
| chrome | texel x ChromeDiffuseScale (0.1) under CubeScale (2) at every angle |
| lamps (Lights atlas) | their texel, glowing by its alpha (Forza's glow mask) |
| `glass` (plain lamp cover) | no texture: clear, the reflection only (#160) |
| `lights_glass`, `lights_gls_noemit` | see-through, opacity max(texel alpha, GlassColor.w) capped by GlassMaxOpacity |
| `lights_gls_*` | opacity GlassMaxOpacity (the lamp shaders start at 1), glows by its alpha |
| `detail_glass_*` | see-through at max(alpha, GlassColor.w) capped by 0.7 (or the car's), the texel tinting what is behind |
| `black_glass` | gloss black: its UVs land on the atlas's white alpha-0 body area |
| windows | DSF's window glass, as ours |
| tiling parts | the Lights atlas wraps (the Mustang GT 05's bowls, tiles -3, 0 and 3); elsewhere a global texture we don't have (tread, carbon, grille mesh): flat dark |

Forza's specular and reflection go onto this renderer's scale the way the converter maps
them (`FORZA_SPECULAR` = `DSF_SPECULAR` x `GLOSS_SPECULAR_SCALE`, `FORZA_REFLECTION` =
`GLOSS_REFLECTION_SCALE`), so a gloss trim converted within the converter's caps draws
alike on both sides and what differs is what the conversion changed.

**Lamps in the lit modes.** The reference's lamps light as the converter's lamp plan types
them (`lights.LampPlan.build` on the same sections: function, side, colour, the high stop
lamp brake-only; head lamps 0x1D when the built car has 0x1D lamps), at DSF's level for
that type, a 0x1D head lamp like a 0x01 one (the converter draws those texels at
`DAYTIME_GLOW`, a fifth, against the type's five times higher level). How much each texel
glows is Forza's alpha. So the reference says where Forza's glow mask puts the light, at
DSF's level. The plan's choices themselves are not judged.

For FH1 `slorange`, the slot supplies only the switch and level (#841).
The shader adds `SideLightsOrangeColor * sidelight * alpha`
(`forza-lenses-re.md`, Glow). Use the colour resolved by `forza_lamp_spec`
and include it in the reference slot key. Scale all three channels by
the DSF palette peak divided by the source peak. A black source stays
black. This preserves the source channel ratios without applying the
source gain again on top of DSF's level. This keeps a white running lamp
and an amber marker distinct even if the plan puts both on white type 3.
All 46 cars with this technique in the 721-car survey have it at LOD 1.
The Boss 429 override (1, 0.5, 0) gives linear green/red 0.214, matching
the port. In the front three-quarter comparison the reference used to
give 0.958 from the white palette entry. The new tint changes 128 lit
reference pixels and leaves the port and the unlit reference unchanged.

**Lamp units behind their lenses (#313).** Until #313 the reference drew some cars' head
lamps as dark patches: the Lotus Carlton's as dark grey with white slivers, the Thunderbird
57's as dark discs with a white crescent, the GTI VR6's as dark with white patches. Forza
draws bright reflector bowls there (its own FM4 thumbnails of the three cars, brightened:
chrome bowls with highlights behind clear fluted glass). It wasn't the lens shading. Behind
most of each lens the reference drew nothing: the dark grey was the backdrop seen through the
glass, and the slivers were the parts of the bowl left over (front view, Thunderbird: 1,339
of the left lens's 1,830 pixels empty, 490 on the `head_light` bowl). The reference sees our
interior entry through its windows, and that entry holds the cockpit's copy of the front and
rear panels, 1 to 10 cm in front of the recessed bowls and reflectors. `car_render.rasterize`
lets interior surfaces lose to the exterior unless clearly nearer: by 0.2% of the depth
behind glass (the cabin through the windows), 3% elsewhere. A lamp lens counted as glass,
so the copy won over the bowl by its 1.3 cm. The float64 depth the bias makes then left the
pixel without a triangle (#320, both sides elsewhere). Only the reference draws lamp lenses
see-through (kind `lens`; ours bakes them), so now `rasterize` makes the interior lose to any
exterior surface behind a lens (`INTERIOR_LENS_BIAS`). Our side's renders are pixel-identical
(253 stored views of 30 cars). Holes under the reference's lamp glass: 2,411 to 317 pixels
over the five views on the X6 M, 1,269 to 154 on the Carlton; the rest is where the copy
stands in front of the lens itself.

Lens shading was tried too, on the three cars against Forza's thumbnails: the lens texel at
its own colour and its alpha as opacity (the converter's bake), and the custom shader's
filter (the texel multiplied over what is behind). With the bowls drawn, both made the
Carlton's lamp a milky plate where Forza shows the bowl's structure, so the lens model stays
as it was (the lens picture at PaintScale x GlassColor over the lamp, opacity
max(alpha, GlassColor.w) capped).

**The cockpit** (`forza_render.cockpit_scene`): the cockpit carbin's static sections and
its needles at rest, as `cockpit.fit` measures them (the main carbin's cabin standing in
for a stub), drawn with `classify_cockpit` on the `_LOD0` atlases, paint not shown
through the cabin's paint-shader trims (their PaintColor isn't the body's), and the main
carbin's body round it at its finest LOD (the converter's coarser shell can close the
cockpit, #157). Forza's digital displays (`digital_gauge*`) and DSF's live digital dials
are drawn live by the games: region `displays`, not compared.

**Against Forza's own pictures** (`render_compare thumbnail`): FM4's 503
`Thumbnails/Thumbnail_<id>.xds` (by FM4 gamedb id) and FH1's, at a camera like theirs and
in the picture's paint: the reference has Forza's shapes, the X6 M's body-coloured
mirrors, the Devon's black stripe and lower body; Forza's studio is darker and its rims
read darker than both renders (`img/render-compare-thumbnails.jpg`).

## The ID buffer: which Forza triangle each pixel is

`car_render.rasterize` returns a `Frame`: per pixel the nearest opaque triangle and up to
two see-through layers in front of it. Both scenes carry per-triangle data, so a pixel's
triangle gives its region and lamp function on both sides and, on ours, its DSF program.

### Interior depth and triangle ownership (#320, #664)

**Confirmed in the offline renderer.** In a scene with both entries, the interior
pass applies its bias in float64 to the fragment's float32 inverse depth. The depth
buffer holds float32. At 90c07c92 a fragment could raise the maximum, clear the old
triangle and then fail the equality test against its own rounded value. The streaming
NumPy pass (`_commit_z_f64`), batch reference (`_nearest`) and native pass
(`dsff_car_render_opaque`) all made that comparison. For example, the Carlton's
nose at `float64(float32(0.2275)) * (1 - 0.03)` beats the plate at 0.2178 but left ID -1.

Keep the product in double precision and round once to the buffer's precision before
the depth test. Both opaque passes now use the same rule. Greatest stored inverse
depth wins, then smallest triangle index on a tie. An opaque triangle owns every
finite depth. Glass alone can still have no opaque triangle and depth minus infinity.
The accelerator requires ABI 7 so a stale DLL cannot silently restore the old rule.
The precision fix left the back-face, window, shell and lens biases unchanged (#550).

**Check against 90c07c92.** Count `isfinite(frame.depth) & (frame.tri < 0)` before
shading. Both runs read the Nov 19 build's own `work/<media>.chnk` beside the same
vanilla archive. The 721 garage views (`VANILLA_CAMERA`, 1000 x 560) went from
1,794,072 such pixels across all 721 cars to zero. Every car gained exactly that
many interior pixels. Depth, exterior triangle IDs and the transparent layers
were unchanged. #664 reproduced exactly on the M3 E30 (1,657), Supra RZ (971)
and RX-7 (438). Checked the fitted 512 x 256 pictures on those three and the
Carlton too.

Five exterior views at 800 x 450, summed per side. The build is newer than #320's
original sample (the exterior now includes cabin geometry, #447 and #579).

| Car | Built car before | Forza reference before | After on each side |
| --- | ---: | ---: | ---: |
| LOT_Carlton_89 | 14,166 | 43,469 | 0 |
| VW_GTIVR6_98 | 9,468 | 30,760 | 0 |
| BMW_X6M_10 | 10,930 | 20,388 | 0 |
| FER_458Spider_12 | 4,230 | 13,656 | 0 |
| FOR_Thunderbird_57 | 9,191 | 12,520 | 0 |

On these 50 frames and the four garage examples, native and NumPy depths and
triangle IDs agreed bit for bit both before and after. The Carlton's `front3q`
view shows what the precision fix leaves open. With only the exterior in the
same frame, 278 pixels show the front plate (`plate_triangles`). With both
entries, 272 of them were empty and now show the interior entry's copy of the
nose. Its inverse depth **after** bias is still 1.01322 to 1.01361 times the
plate's. Changing which surface wins would need DSF's draw and depth rules (#550).
Runs in `out/r320/{before,after}` and `out/r320/parity.log` in worktree
`t3-d89e943a-ba8942788ba5d644`.

### Local chassis colour passes (#550, confirmed-static)

In physical renders of a packed DSF body, the local `_Chassis` and
`_Chassis_LOD1` materials inherit clockwise culling from Driver.exe 1.04
(`0x00BBC491`, `0x00E98600[2] = D3DCULL_CW`, [vehicle submission and
cull state](gui-assets.md)). A type-11 `rs_cullmode` MARP overrides it
per MARH pass, with the state value at MARP +36. The two depth passes
(`C41D2DA4`, `55B3FEFD`) reverse the winding for shadows. Reading the
last state across all passes would select the wrong side for colour.
All 300 local vanilla chassis MACOs checked (161 stored in kind 0, 79 in
kind 1, 60 in kind 2) agree on the six colour passes. The storage entry
can differ from the drawing entry.

Require each colour pass once, with default state or explicit CW culling.
Keep the previous behaviour for other states or incomplete pass sets.
For a verified opaque chassis draw, discard nonnegative projected area
in Y-down coordinates before the Python or native opaque rasterizer.
The surviving faces get no normal-based depth penalty. Smoothed normals
can point away from the camera on a front-facing triangle. The original
triangle indices still identify the surface in each pixel. Garage pictures,
wheel draws, glass and the separate interior depth rules are unchanged.

On native MAZ_RX7_97, full mask 4, the back of `hoodLiner/ID13_frame`
was winning 5,537 pixels despite the bias at 1440 × 420, eye
`(0,1.02,3.4)`, target `(0,.036,1.65)`, horizontal FOV 46°. All now show
hood paint. At 800 × 450 `front3q` with the full entry's bounds, 141
pixels return to hood paint and 16 to cover paint. Adding the interior
at that framing leaves the same 157 liner pixels. Clean mask 2 loses
zero liner pixels in both views. The wider upper seam at mask 4 remains.
The separate Carlton shell overlap above still needs its own resolution.

The eight-car comparison also exposed missing surfaces in the packed FH4
cars (#966). For example, all 275 newly empty pixels across the Integra's
two clean three-quarter views intersect front-facing `backfacingGeo`
triangles skipped by the importer. No garage control changed. Evidence in
`out/colour-cull` and `out/rx7-qa/cull` on `fix/physical-chassis-culling`.

### Matching triangles

The built triangles get their Forza origin by geometry (`render_match.match`), which works
on any build, including those made before this tool: the converter writes every body
vertex at `round(Placement.point(p) x 4096)` (`forza2dsf.vertices.encode_vertices_batch`), so each built
triangle lies on the Forza triangle it came from, exactly for the copied ones and inside
it for the pieces the converter cuts (cutout's badges, damage's split panels). Per built
triangle the match is the reference triangle with the smallest largest corner distance
(Ericson's point-triangle distance), among candidates from a grid: a first pass over the
reference centroids in the neighbouring 1 mm cells finds the copies, a second over 4 cm
cells holding every reference triangle's box widened by 2 cm the rest. Up to 1.5 mm a
corner lies on it; up to 2 cm it is a near match (decimated cockpits, plates and lenses
moved off a face); farther, none. Nothing is added to the archive or the converter.

| Car (out/build) | Exterior triangles | on | near | none |
| --- | ---: | ---: | ---: | ---: |
| FOR_MustangGT_05 | 21,162 | 20,708 | 42 | 412 |
| BMW_X6M_10 | 25,100 | 24,892 | 206 | 2 |
| NIS_370Z_10 | 21,283 | 20,995 | 19 | 269 |
| FOR_MustangGT_05 interior | 44,621 | 44,100 | 511 | 10 |

The built car's own parts: plates are paint quads on the shared atlas's plate
(`plates.PLATE_UV`, region `plates`), wheel parts are what load_scene set on the hubs
(`wheels`), the interior entry seen through the glass is `cabin`; unmatched glass is
`glass`, the rest `other` (not scored; the Mustang's 408 are one Chassis material along
the car's length, open below). Regions: `body`, `trims`, `chrome`, `glass`, `plates`,
`badges`, `wheels`, `front_lamps`, `rear_lamps` (lamp techniques, lenses, covers,
reflectors and the Lights parts of lamp sections, by end), `cabin`, `cockpit`, `gauges`,
`displays`. Window glass is see-through for the labels (the pixel is what is behind it);
lamp glass labels its pixels.

## Scores

Per view and region (`region_scores`, on the region's box):

- **coverage**: `missing`, the share of Forza's region pixels ours doesn't draw as that
  region, and `extra`; for lamps, the share where ours draws nothing at all (a plain cover
  is left out on ours and clear on Forza's, so either side's lamp pixels count);
  `ours_as` / `over`: what the other side shows there (a plate over badges);
- **brightness and colour**: mean L* each side and mean delta E (CIE Lab);
- **detail**: the local contrast of L* (standard deviation over 7 x 7 within the region)
  each side, and `structure`, the correlation of the region's fine structure (L* less its
  9 x 9 mean). Painted on is detail collapsing;
- **drawn as**: the share of our pixels per DSF program (a lamp drawn as shared trim or
  window glass can't glow).

In the lit modes (`glow_scores`), each side's glow is the light its lamps add (`day_lit`
less `day`; the dark render itself), its brightest channel. The levels differ by design:
the converter maps Forza's glow masks onto vanilla's alpha distribution (`lights.md`,
"Vanilla lamp alpha") and darkens red lamps to vanilla's. So each side is taken against
itself: a region's lit shape is where it glows at a quarter of its 95th percentile or more
(and over 0.03); `covered` / `inside` are the shares of Forza's lit shape ours lights and
of ours Forza lights; `spread` (std / mean of the glow over the lit shape) tells a flat
plate from a lamp with structure; `green_red` its hue; `stray` counts glow off the lamps.

**Flags** (`flags_for`, limits in `LIMITS`, the worst view per region and kind kept):
missing or extra over 35%; too dark or washed out by 18 L*; colour off by delta E 25;
detail lost over 50% (where Forza's contrast is 2 or more); structure under 0.25; a lamp
region drawn 30% or more by a program that can't draw a lamp (not lights, gloss or
chassis); no glow (Forza's 95th percentile over 0.06, ours under 0.03); glow elsewhere
(covered and inside both under 30%); flat glow by day (spread under 45% of Forza's);
glow in another colour; a plate 10% or more over badges, lamps or chrome (over a trim it
may be on its holder). Each flag's severity is its size times the region's weight (lamps
3, trims 1.5, the rest 1); a car's score is their sum, and the roster ranks by it.

## Calibration

Known cases, each car rendered from a build that had the bug and one that has its fix
(`out/rc/k-*` in the `t3-1b4e7c10` worktree, `--keep`; `out/rc/calib.py` prints the
table). Bad builds: the main checkout's `out/master` (master of 2026-10-27, before
#143/#163/#164/#175/#177) and `out/build` (master at 50b7cb6, before #190), and two small
builds of these cars from old commits (5e6ce2d, before #178; c5fce5c, before #167). Good:
the same cars built from master d1fbc57 (17 cars), and `out/build` for what was fixed
before it. The flags of the case's region:

| Case | Car | Bad build: flags (car score) | Fixed: flags (score) |
| --- | --- | --- | --- |
| #158 bowls drawn as glass, no front lamp | Mustang GT 05 | drawn as glass 89%, no glow by day and dark, detail lost 78% (14.6) | glows elsewhere than Forza's mask, 29% (2.6) |
| #190 white domes | Mustang GT 05 | flat glow by day (4.4) | as above (2.6) |
| #145 swatch lens tint | X5 M | no glow by day and dark (ours 0.008 / 0.02, Forza 0.16) (12.9) | darker than Forza by day, L* -22 (1.9) |
| #190 flat tail lenses | X6 M | no glow by day and dark (7.4) | colour off, delta E 26 (2.7) |
| #160 flat red tail plate | Devon GTX | detail lost 85%, too dark, flat glow by day (15.2) | colour off, delta E 32 (#166, open) (6.5) |
| #176 cream splitter, vent insert | Camaro ZL1 12 | trims washed out, L* +21 (3.4) | - (1.8) |
| #176 khaki vents | SVT Raptor 12 | trims washed out, L* +10 (2.0) | - (1.5) |
| #176 cream bumper | Express 2500 | trims washed out, L* +23 (11.0) | - (8.7) |
| #167 white plates by day | GTI VR6 | white plate by day, glow 7.2 (7.2) | - (0) |
| #167 | Lancer Evo VI | white plate by day, glow 8.5 (11.1) | washed out by day, structure (4.1) |
| #167 | M3 E30 | white plate by day, glow 7.6; detail lost 54%; drawn as glass 38% (12.3) | - (1.6) |
| #159 plate on the badge | Mazda 2 | plate 18% over the badge (14.7) | - (10.3) |
| #157 shell lid in the cockpit | Audi R10 (10) | cockpit 3.1% covered (12.1) | - (8.8) |
| #157 | Audi R10 (08) | cockpit 4.6% covered (11.0) | - (8.0) |
| #173 trims as shared trim on the player's car | Camaro ZL1 12 | trims detail lost 66% (11.6) | - (1.8) |
| #190 painted-on head lamps | Esperante GTLM | head lamps washed out, L* +26 (7.9) | washed out, L* +29 (9.2): not separated |
| #190 left and right tails differ | Esperante GTLM | glows elsewhere (7.9) | glows elsewhere (9.2): not separated |

15 of the 17 cases separate: the bad build carries the case's flag, the fixed build
doesn't. The limits came from these cars (`LIMITS`, the numbers in its comments): the
glare limit 3 (#167 7.2 to 8.5, fixed 1.6; a 0x01 lamp's texel at full alpha glows 2), the
cockpit cover 2% (#157 3.1 and 4.6%, fixed and controls 0.4% at most), trims 8 L* lighter
(good builds +6 at most, #176 +10 to +23), a plate 10% over badges, lamps or chrome
(#159 18%; the fixed Mazda 2's plate sits on its trim holder). The Esperante's head lamps
look alike to the scores before and after #190 (the reference draws its clear lens over
dark bowls, both builds lighter); left/right symmetry is not measured.

The build of 2026-10-27 shows #160 on 9 of the 10 cars rendered from it: their front lamp
covers are DSF's window glass ("front lamps: drawn as glass" 70 to 100%); on master
(d1fbc57) 3 of 17 still have such covers (Devon GTX, Cougar Eliminator, Golf R).

Flags that remain on fixed builds are differences from Forza that the converter makes on
purpose or that are open: rear lamps darker than Forza by day (the red lamp texels are
darkened to vanilla's, #166), front lamps glowing where Forza's mask doesn't (the
converter lights reflectors and gives head lamps vanilla's daytime glow, #124), the
Esperante's lamps lighter than Forza's.

**Rerun after #313 (2026-10-30).** The 17 cases again, master 6c02916's code against #313's
on the same builds: `out/master` and `out/rc/b-head` (worktree t3-1b4e7c10), and the three
builds that are gone rebuilt from their commits (50b7cb6, c5fce5c and 5e6ce2d, the case's
cars only; `out/r313/b-<commit>` in worktree t3-47f7edee). Runs `out/r313/cal-master` and
`cal-mine`, table `out/r313/calib-table.md` (`out/r313/calib.py`). Every case that separates
on master's code still separates, with the same flag on the bad build: #158, #190 domes, #145,
#190 X6 M, #160, #176 (3), #167 (3), #159, #173. What changed:

- #190 domes: the fixed Mustang's "glows elsewhere than Forza's mask" (29%) is gone: its
  front lamps now have no flag. The domes are inside the reference's bowls, which glow now.
- #190 Esperante head lamps now separate: the bad build is "colour off, delta E 34" on top
  of washed out, the fixed one only washed out (L* +22 against +26 to +29 before). The tails
  still don't.
- #157 (R10 lid) doesn't separate on master's code either: the fixed builds are flagged at
  5.1% and 4.3% (#245: none). It's older than #313, which gives the same numbers (#321).
- New flags on lamps the reference used to draw empty, now lit: the fixed Devon's head
  lamps "no glow" by day and dark (its covers are DSF window glass, #160 above); the
  Oct-27 Mazda 2's the same (window-glass covers); the Mustang's tails "no glow" (ours 0.027
  against the 0.03 floor, Open 8) and too dark. Rear lamps "too dark" go 5 to 7 L* deeper on
  the X5 M, the M3 E30 and the bad Devon (the reference's tails now draw their recessed
  reflectors).
  Car scores move with them (fixed Mustang 2.6 to 10.6, Devon 6.5 to 12.2).

#294's 15 ports (its after-build `out/l8/n2` in worktree t3-a7c21235; `out/r313/s15-master`
against `s15-mine`, flag diff `out/r313/s15-flagdiff.txt`): "glows elsewhere than Forza's
mask" goes on 6 cars: the R8, the 458 Spider (rear), the Mustang, the Thunderbird, the
Carlton, the Esperante (rear). Also gone: "detail lost" on the Carlton's and Thunderbird's
head lamps and the Carlton's tails, "washed out" on the Evo VI's and Esperante's head lamps
and the 458's tails, "colour off" on the Thunderbird's and S60's tails. New:
rear lamps "too dark" on the Carlton (L* -31) and Esperante (-33), deeper on the S60 (-22 to
-36); "no glow" on the Golf R's tails (0.016) and the Mustang's (0.027); "colour off" on the
Esperante's head lamps (delta E 27). The white plate by day flags (glare) don't change: they
measure ours.

**Rerun for #320 (2026-12-15).** The original builds were gone. Rebuilt the
case cars with the historical `port_batch.worker` and the Nov 19 roster's sources
and IDs. Used 56558e37 (before #143) for the early bad build, 5e6ce2d for #176,
c5fce5c for #167, 50b7cb6 for #190 and d1fbc57 for the fixed build. Compared
90c07c92 and the precision fix on exactly those chunks at 800 x 450, five
exterior views for the exterior cases and the cockpit for the R10s. Both Panoz
variants included. Runs under `out/r320/cal/<commit>/{before,after}` in the
worktree above. Across 32 car/build combinations, 1,662,547 missing triangle IDs
went to zero with identical depth buffers.

The same 12 of 17 cases separate on both renderers using today's limits and
lamp model. #158, #190 Mustang and X6 M, #145, #160, #176 (three), #159, #157
(two) and #173 retain their distinguishing flags. Only two flag categories
changed, both on 56558e37's front lamps. The Devon gained colour off in
`front3q` (delta E 23.3 to 25.1), and the Mustang lost the structure flag in
`front` (contrast 2.03 to 1.42). The previously empty areas behind glass now
show the cabin material. On the Nov 19 build, 16 exterior cars plus both R10
cockpits, no flag category changed. The largest score change was +0.019 on
the Thunderbird.

- #157 separates even before this fix. The R10s (2010, 2008) show 3.1% and
  4.6% covered on 56558e37, 0.3% and 0.1% on d1fbc57 and the Nov 19 build.
  No mixed-entry bias in those views. #321's earlier discrepancy remains
  unexplained.
- #167's three glare flags are absent on both renderers. The GTI, Evo VI
  and M3 E30 peak at 3.745, 4.235 and 4.029 (maximum front lamp p95 across
  views) on c5fce5c, below today's 4.3 limit (vanilla p90, #372, `lights.md`).
  On d1fbc57 they reach 0.804, 0.843 and 0.902. The two Esperante cases
  also fail to separate on both renderers.

## Roster

Master ede81a1's full build (the main checkout's `out/build` of 2026-10-29 13:33, copied
before the run; `out/rc/roster-final` in the `t3-1b4e7c10` worktree), exterior views, 573
cars, no errors: car score median 5.2, p90 11.6. The cockpit and traffic views are a
second pass (`out/rc/roster-final-cockpit`). Flags by kind (cars):

| Region | Flag | Cars | What it is |
| --- | --- | ---: | --- |
| trims | detail lost | 242 | Forza's trim texels against the flat shared trim; mostly the converter's design (Open 7) |
| rear lamps | colour off | 222 | the red lamp texels mapped onto vanilla's (#166; comment there) |
| rear lamps | structure | 216 | the lenses baked, Forza's lamp seen through glass |
| chrome | extra | 124 | bare-metal trims on the shared chrome (#154) |
| rear lamps | no glow | 109 | under 0.03 with the running lights: vanilla's tails glow 0 to 0.24 in this renderer (8 cars, 3 under 0.04), so mostly vanilla-like (Open 8) |
| front lamps | structure | 96 | |
| rear lamps | glows elsewhere | 94 | reflectors and lenses lit (#163) where Forza's mask is dark |
| front lamps | drawn as glass | 90 | lamp covers that stay DSF's window glass; vanilla has glass over most of its head lamps too |
| rear lamps | too dark by day | 40 | #166 |
| plates | over badges, lamps or chrome | 44 | over chrome bumpers on most; over a lamp on five race cars (#251) |
| front lamps | white plate by day | 3 | Volvo S60 11 7.7, Venom GT 12 6.1, Boss 429 3.1 (#250) |

The worst-ranked cars (score): FER_458Spider_12 20.7 (head lamps under window glass;
rear lamps' structure), PON_FirebirdTransAm_69 18.0 (tails unlit; trims L* 6 against 69),
DOD_StealthTurbo_96 17.7, FOR_Thunderbird_57 17.6, CAD_6_LMP_02 17.5, AUD_2_R8_06 17.3
(head lamps at about 4% of Forza's glow under lexan covers drawn as window glass, #247),
BMW_15_LMR_99 16.7, CHE_CorvetteGrandSport_96 16.4, NIS_12_GTR_10 16.3,
CHE_ElCaminoSS_70 16.0; `sheet.html` has all 573 and the flag table. Ten cars, ours |
Forza: `img/render-compare-sample.jpg`.

The second pass (the cockpit view and the full entry's two traffic views; 573 cars, no
errors; car score median 3.8, p90 8.6) repeats the exterior's categories at the traffic
LOD (rear lamps colour 199 cars, structure 173, no glow 92: as above). Its own: the cockpit
coverage flag on 134 cars and body, trims and chrome "not drawn" in the cockpit view
(75, 114 and 63 cars), the bonnet and pillars seen through the windscreen at the
reference's finest shell LOD against the converter's coarser one (Open 2); in the traffic
views those cars' body, trims and chrome are drawn (missing under 2%). No issue from it.

Issues from the run: #247 (R8 head lamps), #250 (white plates by day), #251 (plates over
rain lights), a comment on #166. Not filed: the categories above that are the
converter's design or vanilla's behaviour.

## Before/after

`render_compare diff --before A --after B` (`render_diff.py`): the cars whose drawn
data differ are found by hashing, in both archives, each car's three VEHC entries: their
MDXN and NONR's MODL, UPVH and paint palette (SPSR). VO3D (handling, cameras) and VSRT
are left out, so a handling change touches no car. Hashing 573 cars in both archives
reads a few GB; on 17 cars it takes 4 s. Only those cars are rendered, from both builds
against the same Forza reference. Per view, mode and region it reports the share of the
region's pixels that changed (moved, or delta E 6 or more), the delta E, what draws the
region before and after, and the flags each build raises against Forza (fixed, new).
`diff.html` shows before | after (changed pixels outlined) | Forza.

On #190 (the 17 calibration cars built from 50b7cb6 and from d1fbc57 at the same IDs,
`out/rc/diff-190`): all 17 cars' drawn data changed, 6 are drawn differently: the X6 M's
tails (82 to 88% of the region's pixels; "no glow by day and dark" fixed, score 7.4 to
2.7), the Mustang GT 05's head lamps (68 to 79%; 4.4 to 2.6), the Esperante GTLM's head
lamps (91 to 94%), the Golf R's and Mazda 2's tails, the X5 M a little (8 to 15% in the
lit modes). The other 11 render alike: their data differ because #192's handling change
moves the settled hubs (UPVH, a few bytes) and the full entry's atlas is not built byte
for byte the same twice (#84); `diff.json` lists them as `renders_alike`
(`img/render-compare-diff-190.jpg`). 359 s for the 17 cars at 2 jobs (21 s a car
and build pair).

**One frame for both builds (#254).** Each render is framed by the car's extent; in the
diff both builds of a car are framed by the union of their extents (`union_box`), so a
part that moves outward doesn't shift every other pixel. Framed by its own extent, the
Golf GTI 16v's plate 1 to 3 cm further out (#213's builds) put chrome 85%, front lamps 82%,
badges 76% and wheels 42% in the report; with one frame only its plate changes, and the
2-Eleven's plate and the badge it now uncovers. The #190 pair reports what it did before
(the same 6 cars drawn differently, the same regions and shares).

**Added geometry and the cockpit (#249).** The diff lists the cockpit view too (the after
build's eye for both builds), and region `other` as `added`: our triangles with no Forza
triangle under them, such as the virtual displays' housings (`dsf_dial_panel`) and moved
wheel displays (`dsf_dash_panel`), which no region held before. On #249's build
(`out/g147/build` in worktree t3-adf67db3, against master ede81a1): the ARX-02a's new dash
housing is "added, cockpit, 84% of its pixels", the R10's "added, 43%"
(`img/render-compare-diff-added.jpg`); before, both cars listed no change. A build without
`batch-report.json` is read from its `work/<media>.json` reports.

## Runtime

A car (exterior five views, cockpit, full entry two views; 800 x 450): 25 to 45 s, median
about 37 s on this PC (load 1 s, Forza scene and lamp plan 2 to 4 s, cockpit fit 5 s, the
geometry match about 1 s, 2 x 8 rasters and 2 x 19 shades, the scores 1 s a view). The
roster: 573 cars in about 2 h 30 at 4 jobs and then 2 (Idle priority; the tool lowers
itself, its workers inherit it). `--keep` stores 6.6 MB a car (3.8 GB for the roster);
`rescore` scores the stored renders again, 2 jobs about 25 min for 573 cars, and resumes.

## Open

1. The Esperante GTLM's head lamps and its left/right tails (#190) don't separate
   (Calibration). Left/right symmetry is not measured.
2. The cockpit coverage flag (calibrated on the Audi R10s' lid, #157) fires on 134 cars,
   most from the shell: the reference's is the finest LOD, ours the converter's coarser
   one, so the bonnet seen through the windscreen differs by design. It is weighted down;
   a mask of the cabin below the windscreen would make it specific.
3. Glow levels are compared shape against shape, not in absolute terms, except the
   day-time glare limit: the converter maps glow onto vanilla's distribution on purpose.
4. Forza's shaders are approximated: tread, carbon and grille-mesh tiling textures are
   flat; blend states of the lamp glass are guessed (lenses tint what is behind); the
   paint is the built car's palette entry on both sides. Forza's FM4 thumbnails are
   darker and their rims darker than both renders. Calibrating against Forza itself
   (Xenia) is a later task.
5. About 2% of a car's body triangles match no Forza triangle: the main-carbin steering
   wheel, which the converter moves onto the cockpit's rim (#117), and a few others; they
   are region `other`, not scored.
6. The reference uses the current converter's lamp plan for every build (calibration
   builds from older commits included).
7. Trims "detail lost" fires on 242 cars: Forza's trim texels against DSF's flat shared
   trim (the one dark texel). The converter moves detailed trims to the atlas
   (`trim_art`); which of these are real (grille bars drawn flat) is not sorted.
8. "No glow" uses a fixed floor (0.03); vanilla's own tails reach 0 to 0.24 with the
   running lights in this renderer (266 0.04, 182 0.06, 147 0.20, 227 0.03, 229 0.04,
   171 0.09, 205 0, 241 0.24). A limit taken from vanilla's distribution per light type
   would make it a test of "darker than vanilla".
9. The cockpit's shell can still win over exterior parts such as plates. How DSF
   orders the entries remains open (#550). The missing triangle IDs are fixed (#320).
10. #157's cockpit cover case separates again on rebuilt inputs. The cause of
    the earlier false positives (#321) is unknown.
