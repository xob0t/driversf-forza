# Forza materials and textures, and their DSF counterparts

Updated: 2026-12-16

Code: `src/dsfforza/convert/forza_materials.py` (Forza side), `src/dsfforza/convert/dsf_materials.py`
(DSF side, atlas, preview), `src/dsfforza/convert/trim_art.py`, `src/dsfforza/convert/cutout.py`,
`src/dsfforza/formats/fxobj.py`, and `--textures` in `src/dsfforza/convert/forza2dsf/`.

## How FH1 binds textures (confirmed-static)

Each carbin subsection name is a shader technique listed in `media/shaders/Cars/shaders_v16.fxobj`
(257 car techniques; custom ones in `CustomCarShaders.xml` + one `.fxobj` each). Carbins store no
texture names or indices; every technique samples `baseSampler`, bound by technique to one of two
per-car atlases (`damageSampler` and `DamageLightsSampler` take the damaged variants):

| Atlas (main carbin) | lod0 / cockpit | Damaged | Contents |
| --- | --- | --- | --- |
| `nodamage.xds` 1024² DXT5 | `nodamage_LOD0` 2048² | `damage.xds` | interior, badges, emblems, colour swatches; body paint-through has alpha 0 |
| `Lights.xds` 512² DXT5 | `lights_LOD0` 1024² | `damagelights.xds` | lamps, lamp glass, reflectors; alpha = glow mask |

- **Colour/stripe variants:** Many cars ship variants (`nodamage_nostripe`, `nodamageblack`…).
  Two FM4 1950–2000 pack cars (`CHE_CamaroZ28_79`, `PON_TransAm_73`) ship only variants;
  `port_car.extract_car` (`colour_variants`) caches the first sorted variant + `_LOD0` under the
  plain names. For the 21 FH1 cars with per-colour `BaseTexture` in gamedb `Combo_Colors` (e.g.
  F-150 Raptor `nodamagestripe.tga` + `Combo_Colors_Exceptions` `HasStripe`/`ColorStripe`), DSF
  has one chassis texture per car, so the converter bakes `nodamage.xds`.
- **Wheels:** The main carbin's `wheel` section samples `wheel.xds` (256² on 36/40 testdrive cars)
  from `media/wheels/<car>.zip` or `media/wheels/<car>/` (`wheels.md`).
- **Cockpits:** Cabin sections (`interior`, `seatL/R`, `steering_wheel`, needles) use
  `cockpit_<technique>` sampling `interior_LOD0` (`CockpitInteriorHiSampler`), plus
  `interior_emissive_LOD0` for lit dials; exterior sections (`a_pillar`, `hood*`, `mirrorL/R`)
  sample `nodamage_LOD0` (`cockpit.md`). Tiling shaders sample global textures (`treadSampler`,
  `CarbonFiberSampler`, `leather2_NRM`).
- **Paint-through texels:** Alpha-0 regions of `nodamage` hold arbitrary RGB filler (white, mid
  grey, livery lines) where `damage.xds` scratches live; RGB there must never be treated as trim
  colour.
- **UVs:** `atlas = raw * scale + offset` using `m_UVOffsetScale` `(x_off, x_scale, y_off, y_scale)`,
  no Y flip. Subsections fall into three kinds: **textured** (real atlas content), **swatch**
  (< 4 texels or scale 0; one flat colour), and **tiling** (scale >> 1, e.g. tire x31,
  carbon_fiber x246 -> global tiling texture).
- **Alpha test:** Alpha-tested techniques (`emblem`, `badge`, `stripe_badge`…) drop texels with
  alpha < 128. `forza_materials.triangle_alpha_cut` drops triangles whose interior has < 1% texels
  at alpha >= 128 (testing actual triangle interiors rather than UV bounding boxes fixed the F-150
  Raptor's `stripe_badge` black patches on its bed/doors; confirmed-runtime).
- **Baked ambient occlusion (confirmed-static):** First trailing vertex byte (`carbin.Vertex.extra`:
  FH1 4 bytes, FM4 8 bytes) holds per-vertex AO, 0..~107 on open panels (hood/roof/glass 87–107,
  370Z interior median 43, seats 32; correlates 0.4–0.9 with `n_y`). Sections with < 3 distinct
  values or values > 115 (some FM4 sections store constant 0/255) fall back to 0.8. Feeds DSF's
  sky term (`vehicle-model.md`, `forza2dsf.vertex_sky`). Bytes 1–3 appear to be packed tangent.
- **Glass UVs:** Converted glass uses DSF's shared glass materials (`v 0..0.25`, `vehicle-model.md`).

## Technique mapping (`forza_materials.TECHNIQUES`)

| Technique | Forza atlas | Kind | Role | DSF material |
| --- | --- | --- | --- | --- |
| `body`, `body_2` | `nodamage` (alpha 0) | textured | paint | shared PAINT, UV0 on shared paint block (`lights.md`) |
| `window` | `nodamage` | textured | glass | shared GLASS |
| `glass`, `lights_glass`, `lights_gls_noemit` | `Lights` | textured | glass | shared GLASS, except over lamps (#160): plain `glass` omitted (#163), textured covers baked into lamp texels (#164, `lights.md`) |
| `black_glass` | `nodamage` | textured | trim | shared TRIM |
| `black`, `frame`, `bottom`, `plastic2`, `weatherstrip`, `matte_colors`, `misc`, `rubber_trim`, `bumper_frame`, `undercarriage`, `race_kit_red` | `nodamage` | mostly swatch | trim | shared TRIM (`--swatch-trims`: Chassis); visible light artwork, dark detail or mid-grey -> host Chassis scaled by texel scale ("Trim artwork", "Flat black grilles"); with Forza specular/reflection -> gloss copy of host Lights ("Gloss") |
| `chrome`, `chrome_2`, `chrome_3`, `chrome_bump`, `lights_chrome` | `nodamage` / `Lights` | textured or swatch | chrome | `GLOBAL_LOD_Chrome` (full), `GLOBAL_Chassis_Chrome` (exterior) ("Chrome trim") |
| `carbon_fiber` | global | tiling | trim | shared TRIM |
| `interior` | `nodamage` | textured | textured | host **Chassis** (stride 28) |
| `emblem` | `nodamage` | textured, alpha-tested | textured | host Chassis or gloss copy of Lights ("Gloss"); transparent triangles dropped |
| `badge` | `nodamage` | alpha-tested | textured | transparent triangles dropped; partially hidden quads cut out ("Badge plates") |
| `taillight2S`, `tail_light`, `reverse_light`, `textured_reflector`, `indicator_left/right`, `hidhead`, `oldhead`, `slorange`, `drlwhite`, `detail_glass_red`, `detail_glass_clear` | `Lights` | textured | textured | host **Lights** (stride 32, UV1 = UV0); `detail_glass_*` bakes lamp behind it (`lights.md`) |
| `fogred` | `Lights` | swatch | textured | host Lights, solid cell |
| `tire` | global | tiling | tyre | shared TYRE (unwrapped onto vanilla tread/sidewall, `wheels.md`) |
| `rim`, `chrome_rim`, `outer_rim`, `inner_rim`, `wheel_black`, `wheel_emblem` (`wheel`) | `wheel.xds` | textured / swatch | textured | host **Chassis** or gloss copy of Lights in wheel MODL part (`wheels.md`) |
| `blur_rim`, `blur_lip`, `chrome_blur_*`, `liveryBadge` | — | — | skip | dropped (`liveryBadge` has unit-square livery UVs that map onto arbitrary atlas strips, e.g. Agera dash/wing) |

- **Shared TRIM (`GLOBAL_Chassis_Simple`):** Samples shared chassis atlas `00122b73d1fa1227`
  (1024 x 512). All converted trims sample its uniform dark block `forza2dsf.TRIM_UV`
  `(0.969, 0.496)` (most common vanilla single-texel trim, 46 hosts), preventing tiling noise
  such as Veyron carbon fibre. With `--damage`, exposed under-bonnet/boot trims project onto the
  atlas engine-bay pictures and panel undersides use paint (`damage.md`).
- **Plates:** `numberplate` quads are replaced by DSF plates; `numplate` (plate lamp strip) stays
  trim (`plates.md`).
- CLI: `uv run dsff forza_materials <car dir> --colours`.

## DSF side (confirmed-static)

- **Host textures and materials:** Full entry holds one chassis TEXC (Desanne: 512² DXT5, 4 mips,
  `0x55080` bytes) and two local MACOs: `Chassis` (stride 28, specular 0.03) and `Lights` (stride
  32, specular 150, reflection, `g_texDecalNormalMap`). Exterior `Chassis_LOD1`/`Lights_LOD1`
  reference the full entry's TEXC UID; one interior submodel also uses full `Chassis`.
- **Alpha channel:** Specular/glow mask. On non-lamp texels it tracks luminance
  `(lum - 45) * 0.55` (correlation 0.9–0.99); on lamps it peaks at bulbs and is mapped via
  vanilla-matched per-hue curves (`LIGHTS_ALPHA = "matched"`, `lights.md`). Paint-through
  `nodamage` texels become `DEFAULT_PLAIN` `(74, 72, 74, 15)`.
- **Atlas packing (`dsf_materials.Texturing`):** Recursive XY cuts split UV triangles along empty
  seams (minimum-area split for L-shapes); a skyline packer fits all regions at the largest uniform
  scale with 4-texel real-content borders, plus 8 x 8 solid cells for swatches/paint.
- **Install modes & merging:** `replace` (default) overwrites the host chassis TEXC in place
  (0 size growth, UIDs unchanged); `clone` adds a new TEXC + cloned MACOs (`+0x55080` full).
  `merge=True` creates one SBMC per material instead of per (section, material), keeping submodel
  counts well below vanilla maxima (kind 0: 374 SBMC, kind 2: 41).

## Badge plates

Confirmed-static and confirmed-runtime. Alpha-tested badge quads (e.g. `PEU_205T16_84`
`trunk/badge` "205 turbo 16", Firebird "TRANS AM", DMC-12 rear grille strip) paint solid RGB
across alpha-0 background texels. Because DSF's Chassis material lacks an alpha test, kept quads
drew as solid coloured rectangles (100–860 cm² of hidden area across 40 testdrive cars).

**Fix (`src/dsfforza/convert/cutout.py`):** Before atlas planning, every kept alpha-tested triangle
with at least one passing and one hidden texel centre inside it (`0 < passed < inside`,
`CUT_MIN_HIDDEN = 0.0`, `CUT_MIN_TEXELS = 1`) is replaced by geometry covering only passing texels
(`ALPHA_PASS = 128`): 2-texel margin mask (`MASK_MARGIN`), marching squares at the half-alpha
contour, Douglas-Peucker simplification (`CUT_TOLERANCE = 0.5` source texels at LOD 0–2, the
discrete mask's half-texel sampling width; `x max(1, LOD - 1)` beyond -> 1.0 at LOD 3, 1.5 at
LOD 4, 2.0 at LOD 5), ear clipping with hole bridging, and clipping to the source triangle so
shared edges match cleanly (barycentric interpolation of position, UV, normal, AO). Fallback
reduces simplification then uses rectangles. Triangles whose interior texel centres all pass
(`passed == inside`) are left untouched even when transparent texels fall inside `MASK_MARGIN`
(guarding against 116,866 zero-hidden-area triangles at LOD 1 across the 721-car roster that a
naive `0 < 0.0 * inside` check would cut for +1.29M extra triangles and 0 m² removed). Confirmed
in game on 205 T16 and Firebird.

**Full-roster derivation and limits (721 cached cars: 573 disc + 148 FM4 DLC, #530):**
Forza's alpha test discards every texel `< 128`. Cutting every partially-hidden triangle removes
19,036 previously uncut triangles at LOD 1 across 487/721 cars (4,142 with `< 8` texels, 15,426
with `< 20%` hidden), removing opaque fringes up to 431 cm² (`KEN_T440_12` `body/badge`), 303 cm²
(`CHE_BelAir_57` `body/emblem`), 141 cm² (`VW_SciroccoS_81`), 101 cm² (`FOR_1_Fusion_11`), 82.5 cm²
(`POR_CarreraRS_73`), 60.6 cm² (`SUZ_1_SX4_11`), 46.3 cm² (`MER_ML63AMG_09`), and 40.4 cm²
(`FOR_MustangBOSS429_70`). Measured texel-centre error across 8 badge/emblem cars (111,366 exact
triangles at LOD 1): `tol = 0.0` has 0.000% FN / 0.000% FP; `tol = 0.5` has 0.103% FN / 0.450% FP
with 41% fewer triangles; `tol = 0.75` jumps 12.5x to 1.284% FN / 0.613% FP.

Roster geometry cost (721 cars; unaligned raw MDXN geometry estimate `6 * dTris + 32 * dVerts` at
stride 32; actual packed aligned MDXN deltas can be slightly larger — e.g. `AST_DBR1_58`'s same-cabin
exterior MDXN grew `0x24b800 -> 0x2bb800`, +448 KiB vs +434.3 KiB raw estimate, and its final fallback
to `0x203000` is confirmed):

| Variant | Exterior LOD 1 (cars / tris / med / max KiB) | Full LODs 3+4+5 (cars / tris / med / max KiB) | Est. over `STATIC_READ_BUFFER` (`0x280000`) |
| --- | --- | --- | --- |
| Old (`0.2`, `8`, `0.75 * max(1, lod - 1)`) | 591 / 585k / 15.4 / 657.7 (`FER_330P4_67`) | 697 / 768k / 31.9 / 554.6 (`AUD_2_SportQuattro_86`) | baseline (0 full, 0 ext step-downs) |
| **New (`0`, `1`, `0.5 * max(1, lod - 1)`)** | 632 / 1,227k / 39.1 / 864.8 (`FER_330P4_67`) | 700 / 943k / 40.0 / 659.0 (`AUD_2_SportQuattro_86`) | **0 full** est. (max `DEL_DMC12_82` `0x27a888`); 49 ext projected to step `chase_cabin` (0 rotor/LOD loss projected; not packed for all 721) |
| Constant `0.5` (no LOD scale) | same as above | 700 / 2,183k / 95.8 / 1,451.4 (`AST_DBR1_58`) | **4 full** (`AST_DBR1_58` +468 KiB -> `4:4,8:5,16:5` no rotors; Sport quattro, Country Squire, DMC-12 -> `4:4,8:4,16:5` no rotors) |
| Exact `0.0` (no simplification) | 632 / 2,127k / 65.1 / 1,485.1 (`AST_DBR1_58`) | 700 / 3,867k / 172.8 / 2,492.0 (`AST_DBR1_58`) | **6 full** (up to +1.5 MiB), **110 ext** |

Engine limits (`spool-limits.md`): cutout replaces triangles in place so NONR (`0x6D000`/`0x1000`),
DRSP children (`1100`), graphics pool (`1872`/`32768` nodes), and draw queue (`16384`/frame) add 0;
max badge vertex delta is 23,483 (`FER_330P4_67`, well below 16-bit 65,536, and `add_geometry`
splits at 65,533). The binding build check is `port_car.STATIC_READ_BUFFER` (`0x280000`), which
rules out `tol = 0.0` and constant `0.5` at far LODs (where Forza decimates body meshes by
`1.8x`/`2.3x`/`5.3x` linear scale at LODs 3/4/5 while badge quads keep full 1024² UVs). Why the
far-LOD multiplier is `max(1, LOD - 1)` rather than a rule derived from decimation or entry packing
stays open in #530.

### Badge plates: fitted-rule audit (2026-12-16)

`convert/cutout.py` audited against AGENTS.md (classes as in `wheels.md`):

| Rule | Value | Class | Note | Issue |
| --- | --- | --- | --- | --- |
| `ALPHA_PASS` | 128 | derived | Forza's alpha test drops texels under half alpha | |
| Marching squares, ear clipping, barycentric vertices | — | derived | exact passing-texel geometry on source surface | |
| `CUT_MIN_HIDDEN` | 0.0 (`passed < inside`) | derived | Forza's alpha test hides every texel `< 128`; every partially-hidden triangle is cut (#530) | |
| `CUT_MIN_TEXELS` | 1 | derived | cut any triangle with `>= 1` passing and `>= 1` hidden texel centre inside (#530) | |
| `CUT_TOLERANCE` | 0.5 texels | derived | half-texel sampling width of marching squares on the 1-texel lattice (0.10% FN vs 1.28% at 0.75; `tol = 0` pushes 110 ext / 6 full past `0x280000`, #530) | |
| `x max(1, LOD - 1)` past LOD 2 | 1.0 / 1.5 / 2.0 texels at LOD 3 / 4 / 5 | fit | constant `0.5` overflows `port_car.STATIC_READ_BUFFER` (`0x280000`) on 4/721 full entries, but `max(1, LOD - 1)` itself is not derived from Forza's LOD decimation or aligned packing | #530 |
| `MASK_MARGIN` | 2 texels | numeric | keeps neighbouring triangle pieces meeting on shared edges | |

(`chassis_variants.py` has no fitted rules: chassis record type 5 and part-0 copies are vanilla's.)

## Chrome trim

Confirmed-static and confirmed-runtime. Vanilla vehicles draw chrome with two shared materials
sampling shared chassis texture `00122b73d1fa1227` (reflection 1, specular power 150;
`GLOBAL_LOD_Chrome` adds a static cube map; UV0 around texels 972–980 x 404–424, grey ~98;
UV1 damage decal):

| Entry | Material | Vehicles (of 150) | Triangles | Layout |
| --- | --- | ---: | ---: | --- |
| full (kind 0) | `GLOBAL_LOD_Chrome` `a012f01306d57a2a` | 96 | 374k | stride 32, MODL flag 5 |
| full (kind 0) | `GLOBAL_Chassis_Chrome` `00128338d7fd1027` | 9 | 21k | stride 32, flag 5 |
| exterior (kind 2) | `GLOBAL_Chassis_Chrome` | 148 | 322k | stride 32, flag 5 |
| exterior (kind 2) | `GLOBAL_LOD_Chrome` | 8 | 12k | stride 32, flag 5 |

- **Converter rule:** `forza_materials.CHROME` (`chrome`, `chrome_2`, `chrome_3`, `chrome_bump`,
  `lights_chrome`, plus `chrome*` prefix after blur/badge rules) maps to `GLOBAL_LOD_Chrome`
  (full) and `GLOBAL_Chassis_Chrome` (exterior) at `forza2dsf.CHROME_UV` `(0.9536, 0.8135)`,
  UV1 replaced by `damage.DamagePlan`, untouched by `damage.split_exposed`. Present on 571/572
  cached cars (478 >= 0.1 m², median 0.26 m², max 14.8 m²). Cockpit exterior chrome also uses
  `GLOBAL_LOD_Chrome` since #232 (`cockpit.md`). Open: whether Forza's chrome shader tints
  reflection on dark chrome texels (4% of chrome area, e.g. 370Z exhaust, Express mirrors).
- **Boss 429 black parts & upgrade bonnets:** Forza's `FOR_MustangBOSS429_70` genuinely draws its
  scoop (`hooda`), spoiler (`winga`) and louvres (`body`) as near-black `matte_colors`
  (texel `(18, 17, 18)`, `SpecularAmount 1`, `SpecularPower 5`), and its lower-body sky shading
  matches vanilla host 193. The mismatched body-colour scoop seen from cockpit view was caused by
  upgrade bonnets (`hoodCIrace`, `hoodPSrace`, `hoodb..hoodq` present in 112/572 cockpit carbins);
  `cockpit.fit` now applies `forza2dsf.vanilla_sections` to drop non-vanilla variants.

## Trim artwork

Confirmed-static and confirmed-runtime. Opaque light/coloured artwork authored on trim techniques
(e.g. `ALF_GTA_65` `body/misc` quadrifoglio triangles, Crossfire side strakes, Veyron roof scoops
and engine cover) previously drew black on `GLOBAL_Chassis_Simple`.

**Rule (`src/dsfforza/convert/trim_art.py`, `split_trim_art`):** Before atlas planning, trim
triangles move off shared TRIM when:
1. >= 50% of interior texel centres (or corners+centroid if none) have alpha >= 128;
2. Visible from outside: orthographic depth buffers (2 cm pixels, glass transparent) from 8 level,
   8 at 35° elevation, and 1 top-down view (inward-pulled corners or centroid within 2 cm of buffer
   depth), keeping hidden underbody/engine-bay frames on TRIM so `damage.split_exposed` still
   projects engine-bay textures when panels detach;
3. Technique is not `black*`, `mirror*`, `numberplate`, `numplate`, `undercarriage`, `engine`,
   `cage`, or `bottom`.

Classified triangles split into:
- **Bare metal -> shared chrome (`dsf_trim_metal#<grey>`):** `trim_art.is_metal` triggers when the
  technique name contains `metal`/`alum`/`steel` OR opaque texels are flat neutral grey (mean
  chroma <= 24, luminance std <= 12, brightest channel < 240). Painted, detailed, or white artwork
  stays on the atlas. Uses vanilla chrome greys nearest Forza's scaled grey ("Bare-metal greys").
- **Light artwork -> atlas (`dsf_trim_art`, `dsf_trim_art_lights`):** brightest channel >= 128.
- **Detail / mid-grey -> atlas or colour cell:** see "Flat black grilles" below.
- **Atlas budget (`dsf_materials.ART_MIN_SCALE_SHARE = 0.90`):** If artwork reduces atlas uniform
  scale below 90% of the no-artwork scale, `Texturing.plan` flattens detail subsections first,
  then artwork subsections, to single mean-colour cells.

**Whole UV charts (#307):** Per-triangle classification split textured quads whose dark triangles
fell below `DETAIL_MIN_LEVEL` (e.g. F40 `body/frame` engine picture split diagonally).
`trim_art.whole_charts` groups triangles by UV chart (`uv_charts`, shared vertex or matching
position+UV0): if a chart contains atlas-bound triangles and its pooled opaque texels pass
`classify_texels` as art/detail, the chart's other opaque trim/grey triangles join that class.
Across 573 cars (LODs 1/3/5), split charts drop from 7,852 (535 cars) to 4,874 (494 cars),
changing 324 cars (1,634,218 -> 1,649,636 triangles; 2,630 -> 2,745 m²).

Roster impact (573 cars, LOD 1, initial artwork+metal pass): 390 cars get trim artwork (114,531
triangles, 60.3 m²: 74,618 bare-metal chrome on 304 cars, 39,913 atlas; 12 cars use flat fallback;
non-finite UVs on `GMC_YukonXL_01` safely ignored). Verified in game on GTA and Veyron.

## Forza's trim shaders

Confirmed-static via Xbox 360 shader disassembly (`src/dsfforza/formats/fxobj.py`, `dsff fxobj`).
`shaders_v16.fxobj` contains 240 pixel shaders with big-endian D3D constant tables and Xenos
microcode:

- **Trim shaders (95 of 113 shaders with `PaintScale` and no `PaintColor`, e.g. `0x86914`):**
  Multiply `baseSampler` (`tf0`, lerped with damage texture) by `PaintScale` (default 1.0) before
  diffuse lighting, add Phong specular + Fresnel cube reflection, and output `sqrt(colour)` (gamma 2):
  ```text
  tfetch r6.xyz_, r0.xzz, tf0              // baseSampler
  mul    r6.xyz_, r6.xyzz, c159{PaintScale}.xxxx
  mul    r1.xyzw, r6.xyzz, r1.xyzw         // times the diffuse light
  ```
- **Paint shaders (`PaintColor`, e.g. `0x7a3e8`, and `PristinePaintScale` variants `0x85a3c`):**
  Premultiply texel by alpha and blend paint behind low-alpha texels:
  `base = texel * a + paint * PaintScale * (1 - a)` (multiplying texel by `PristinePaintScale`
  first when present). `PaintScale` never mixes body paint into opaque trims (#58).
- **Phong specular (`0x85a3c`, `0x86914`; #176):** Reflects view vector `R = 2(N.V)N - V`, dots
  with `psLightDirWS` (`dp3_sat`), applies `log -> * SpecularPower (c124/c168) -> exp` =
  `(R.L)^SpecularPower`, multiplied by `SpecularAmount * shDirectionalColourAndLum.w *
  SpecularColor (c125)`. No `N.L` or texel factor. Same Phong form as DSF's `(R.V)^g_hSpecularPower`
  (not Blinn `(N.H)^p`).
- **Per-technique shader mapping (`media/cars/Shared.zip` `ShaderSettings/Normal.xml`, 286
  techniques, overridden by per-car `ShaderSettings.xml`):**
  - 34 techniques have `PaintColor` (`forza_materials.PAINT_TECHNIQUES`: `misc`, `plastic`,
    `plastic2`, `matte`, `matte_colors`, `weatherstrip`, `emblem`, `engine`, `cage`,
    `race_kit_red`, bodies…) — their `PaintScale` does not touch opaque texels.
  - 57 have `PaintScale` without `PaintColor` (rims #109, `badge` 0.5, `smooth_metal`, `rubber`,
    lamps) — scales texels.
  - `frame`, `black`, `rubber_trim`, `bumper_frame` have neither.
  - `forza_materials.texel_scale`: uses `PristinePaintScale` on paint/unscaled techniques (e.g.
    Veyron `frame` 0.3), `PaintScale` on the others, else `1.0`. Applied in linear light
    (`fm.scale_texels`, `fm.scaled_family` `<technique>@<scale>`).

## Flat black grilles

Confirmed-static and confirmed-runtime (#58, #91). Textured dark trims such as grille slats and
headlamp doors (e.g. `MRC_CougarEliminator_70` `hooda/misc` bars 60–120, `headlightLdown/misc`
bars 40–90) previously lost all bar detail on `GLOBAL_Chassis_Simple`.

**Classification (`trim_art.classify_texels`, after `fm.scale_texels`):**
- **bare metal** (`is_metal`, judged on painted texels) -> shared chrome (`dsf_trim_metal#<grey>`);
- **light artwork** (max channel >= 128) -> atlas (`dsf_trim_art`);
- **detail** (`local_contrast` over 5 x 5 opaque window: median max luminance >= 40 and
  `max - min >= 20`) -> atlas (`dsf_trim_detail`, needed because grille triangles can span only
  ~4 texels);
- **grey** (flat colour, brightest channel >= 48, e.g. Volt/DMC-12 bumpers) -> single colour cell
  (`dsf_trim_grey`);
- **flat near-black** -> shared trim, or colour cell on gloss material when Forza adds specular /
  reflection ("Gloss").

**Roster survey (573 cars, LODs 1/3/5, 512²):** 553 cars change; 201,065 LOD-1 triangles move
off shared trim (median 195/car: 129,267 detail on 544 cars, 71,766 grey on 397, 32 scaled
artwork). Atlas scale drops on 190 cars (median 3.1%, max 10%); 97 cars flatten detail to colour
cells to keep the 90% budget while preserving artwork. Confirmed in game on Cougar Eliminator
(visible centre grille slats; hidden headlamp doors fixed separately in #88/#123, flat gloss/grey
preservation across rebuilt sections fixed in #173/#177).

## Gloss: Forza's specular and reflection on trims and rims

Confirmed-static and confirmed-runtime (#87, #108, #143, #176).

**Forza defaults (`ShaderSettings/Normal.xml`; `ShaderSettings/Tire/` differs for wheel carbins;
`forza_materials.GLOSS_DEFAULTS` and `SPECULAR_COLOUR_DEFAULTS`):**

| Technique | SpecularAmount | SpecularPower | SpecularColor | FresnelScalar | CubeScale |
| --- | ---: | ---: | ---: | ---: | ---: |
| `misc` | 0.2 | 20 | 1.0 | 0.1 | — |
| `plastic2` | 2 | 8 | 0.4 | — | — |
| `plastic` / `plastic_simple` | 1 | 120 | 0.4 | — | — |
| `matte_colors` / `matte` | 0.75 | 20 | 0.3 | — | — |
| `rubber_trim` | 1 | 10 | 0.5 | — | — |
| `weatherstrip` | 0.3 | 5.5 | 1.0 | 0 | — |
| `bumper_frame` | 4 | 128 | 1.0 | — | — |
| `badge` | 4 | 128 | 1.0 | 1 | — |
| `emblem` | 0 | 75 | 1.0 | 1 | 0.8 |
| `frame`, `undercarriage` | 0 | 128 | 0.04 / 1 | 0 | — |
| `rim` | 0 | 1.5 | 0.0 | 1 | 1.5 |
| `inner_rim` | 4 | 128 | 1.0 | 0 | 1.5 |
| `outer_rim`, `rim_V2` | 4 | 128 | 1.0 | 1 | 1.5 |
| `chrome_rim` (chrome) | — | — | — | — | 1, `ChromeDiffuseScale` 0.5 |

`black`, `wheel_black`, `grille1` have neither specular nor reflection.

**DSF materials and pixel shaders (disassembled SSIC GPCH programs):**

| Material | Where | Pixel shader (per texel `tex`) |
| --- | --- | --- |
| `GLOBAL_Chassis_Simple(_LOD1)` | shared trim (148 cars) | `light * tex.R + 0.01 * tex.G * (R.V)^7.5`; no reflection |
| `GLOBAL_LOD_Chrome` / `GLOBAL_Chassis_Chrome` | shared chrome | `light * tex.R + tex.G * (R.V)^150 + env * tex.G * 1`; grey only, no Fresnel |
| `GLOBAL_Tyre(_LOD1)` | tyres | `light * tex.R + tex.G * (R.V)^30 + env * tex.G * 0.5 * max(0.2, 1 - N.V)` |
| `<car>_Chassis` (stride 28) | 143 full + `_LOD1` ext | `light * tex.rgb + 0.03 * tex.a * (R.V)^24`; no reflection |
| `<car>_Lights` (stride 32) | 148 full + 149 ext | `light * tex.rgb + 1 * (R.V)^150 + env * tex.G * 1 * max(min, (1 - N.V)^1 - 0.5) + tex.a * lamp_colour` |

`<car>_Lights` is the only per-car material with reflection and unmasked specular; with vertex
lamp index (s9 byte 2) = 0 its glow term is zero, so cloned copies work safely on trims and rims.

**Converter mapping (`dsf_materials.GlossMaterial`, `gloss_material`, `Texturing._plan_gloss`,
`forza_materials.gloss_params`):** Full and exterior entries clone the host's Lights MACO (seeded
UIDs, up to `GLOSS_MAX_MATERIALS = 12` per car; median 8, ~11–12 KB/MACO, stride 32; cockpit
exterior parts take up to 6 copies since #232, `cockpit.md`). Applies to visible flat near-black
trims (`dsf_trim_gloss~<tech>`, colour cell), atlas trims (`dsf_trim_detail`/`grey`/`art`),
badges/emblems, and rims (`chrome_rim` scales texels by `ChromeDiffuseScale`). Parameters:
- **Specular intensity:** `GLOSS_SPECULAR_SCALE (0.01) * SpecularAmount * SpecularColor`, capped
  at `GLOSS_INTENSITY_MAX (0.0625)`, dropped below `GLOSS_MIN (0.005)`.
- **Specular power:** `SpecularPower * GLOSS_POWER_RATIO (1)` clamped to `4..150` (#176 fixed the
  initial `/4` Blinn assumption and added `SpecularColor` RGB mean).
- **Reflection:** Schlick Fresnel (power 5, bias `F0(FresnelIndex)`; chrome: power 16, bias 1),
  amount `GLOSS_REFLECTION_SCALE (0.5) * CubeScale * FresnelScalar * 255 / green`, capped at 16
  (`green` = mean drawn texel green, floor 16 on atlas regions and 2 on colour cells).
- Quantised on geometric steps (`GLOSS_STEPS`: intensity 2x, power 1.41x, reflection 4x); rarest
  merge past 12 materials.

**Roster impact of Phong power & `SpecularColor` (#176, 573 cars, LOD 1 exterior body):**

| Metric | Before #176 (`/4`, no SpecularColor) | After #176 |
| --- | ---: | ---: |
| Body triangles with sun specular | 1,487,826 (573 cars) | 1,169,099 (566 cars) |
| Broad-lobe triangles (DSF power <= 8) | 1,114,023 (1,019 m²) | 549,565 (408 m²) |
| Triangles with intensity >= 0.0156 | 930,455 | 392,406 (368,867 rims/badges at power 128) |
| Cars with >= 0.1 m² lighting at once (int >= 0.0156, pow <= 8) | 324 | 6 |
| Cars with >= 0.25 m² lighting at once | 125 | 2 |

Confirmed in game (Cougar Eliminator, Boss 429, Focus RS500, Continental, 300SL, Camaro ZL1 12,
SVT Raptor, Express 2500): satin-black scoops/grilles and gloss/chrome rims match Forza without
blown-out cream/khaki flat panels.

## Bare-metal greys

Confirmed-static and confirmed-runtime (#154, #302). Vanilla exterior chrome (149 vehicles, 156
materials on `GLOBAL_Chassis_Chrome`/`GLOBAL_LOD_Chrome`, mean R 43–156, median 80; 117 vehicles
vary > 30 levels p10–p90) selects grey level per part via UV0 on shared chassis texture
`00122b73d1fa1227` (R = diffuse grey, G = specular/reflection mask):
- **Ramp (`x 904..1023, y 392..443`):** constant per column; `x 972..1021` falls smoothly from
  R 103 (G 126) to R 45 (G 58), `G ≈ 1.25 R` (`x 904..963` rougher ramp R 90 -> 41).
- **135 block (`x 904..941, y 229..266`):** R 135, G 135 (6 vanilla cars, 1.2 m²: Impala taxis,
  RS6 Avant).
- **156 block (`x 838..869, y 420..445`):** R 156, G 198 (103 vanilla cars, 8.4 m², mostly small
  parts). Excluded for converted bare metal (#302): G 198 caused sky-reflection bloom halos on
  large panels (Veyron scoops, One-77 grille) in game.

**Converter rule (`trim_art.metal_grey`, `forza2dsf.CHROME_GREYS`, `chrome_grey`, `chrome_uv`):**
Each bare-metal trim subsection (`dsf_trim_metal#<grey>`) picks the column in the ramp or the 135
block whose R is nearest Forza's scaled diffuse luminance (`fm.texel_scale` in linear light; e.g.
Veyron `frame` at `PristinePaintScale 0.3` -> 133). Grey is part of the vertex key. Forza's own
`chrome*` techniques keep `CHROME_UV` (R 98, G 122). Across 573 cars (LOD 1), 303 cars have bare
metal (74,593 triangles, 33.5 m², Forza grey p5–p95 130–228 median 168): 33.25 m² take the 135
block and 0.2 m² (11 cars) take the ramp (74–103). Confirmed in game without bloom on Veyron,
One-77, Monte Carlo SS 11, Q7, and Crossfire.

## Large pictures outside the cabin (#299)

Confirmed-static and confirmed-runtime. Mid-engine cars without modelled engines draw the engine
bay as a `nodamage.xds` picture on trim triangles (e.g. `FER_F50_95`: 210 x 150 texels over
1.37 m² = 131 texels/m in Forza). Uniform 512² atlas packing (0.516x) shrank it to 68 texels/m
while tiny badges got 500–1,800 texels/m.

**Fix (`dsf_materials.Texturing._floors`, `_pack`):** Any `nodamage` region outside
`CABIN_SECTIONS` covering >= `FLOOR_MIN_AREA` (0.25 m²) at the finest planned LOD and using
>= `FLOOR_MIN_COVER` (40%) of its rectangle texels is floored to >= `FLOOR_DENSITY` (120 DSF
texels/m, capped at Forza's own resolution), with total raised area <= `FLOOR_MAX_SHARE` (15% of
atlas). Cabin, Lights, and cockpit atlases remain uniform. `ART_MIN_SCALE_SHARE` is evaluated
without floors (`Texturing.use_floors`) so raised artwork never forces other artwork flat.

**Roster (573 cars):** 49 cars get a raised region (engines under glass/louvres on F50, F40, F430,
Gallardo LP570, XJ220, GT40, R390 GT1, Genesis Coupe RMR; large exterior trim/decal art). Uniform
scale is unchanged on 28/49, median ratio 1.00, < 0.95 on 3 (Genesis Coupe RMR 0.909, F50 0.920,
Z4 sDrive28i 0.940). Confirmed in game via `deck` probe view on F50, F40, and F430 Scuderia.

## Open

1. **Real alpha-test material:** Exterior badges are currently cut as geometry (`cutout.py`, median
   39 KiB ext / 40 KiB full MDXN, up to 865 KiB). The interior Dials material (`g_hAlphaTestRefValue`)
   is a candidate template for a zero-geometry alpha-test material.
2. **Damage textures:** `damage.xds` / `damagelights.xds` and DSF's damage decal path.
3. **`.fxobj` technique tables:** Parsing technique -> pixel shader -> sampler tables would make
   custom-shader atlas selection and `PaintScale`/`PristinePaintScale` authoritative, and clarify
   whether `chrome` tints reflection by texel colour (4% dark chrome texels).
4. **Trim artwork edge cases:** `black*` techniques remain on shared trim regardless of texels;
   bare-metal greys > 135 clamp to 135 and drop tint; external visibility omits purely downward or
   narrow-gap views.
5. **Gloss limits:** On atlas regions DSF masks reflection by texel green (grille bars reflect more
   than gaps, unlike Forza); `GLOSS_SPECULAR_SCALE` / `GLOSS_REFLECTION_SCALE` were calibrated on
   5 cars by day.
