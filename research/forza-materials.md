# Forza materials and textures, and their DSF counterparts

Updated: 2026-12-27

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

- **Colour/stripe variants:** The first factory finish selects the main and cockpit sheets.
  See “Factory artwork and palette order” below for the ZIP lookup and the one-sheet limit.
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

## Factory artwork and palette order (#1209 phases 1 and 2, confirmed-static)

The ordered factory query in [paint-re.md §7](paint-re.md) gives palette index zero.
Join `Data_Car.Id = Combo_Colors.Ordinal` in the source game's database (merged for
FM4 DLC), order by `Sequence` ascending and take the first row. All 721 first sequences
are 1. Replace the extension of its `BaseTexture` with `.xds` and `_LOD0.xds` for the
two ZIP members, matching case-insensitively. Without a usable database, name or main
member, take plain, then the first sorted main variant. A missing matching LOD0 falls
back to plain LOD0. Only `TOY_RAV4Sport_04` lacks a counterpart, for
`nodamage_silvertrim.tga` on sequences 10–18. Its first finish is plain.

`port_car.extract_car` keeps the canonical filenames. The `source.json` stamp records
the requested stem in `default_base` and the actual substitutions in `variants`.
With a live source a changed request refreshes both files. Cache-only conversion
uses the existing files and stamp, including legacy plain caches. A cache alone
cannot recover a missing sheet.

### Roster check against 33bfe4a5

Compared the retail ZIP directories and CRCs to the old and new picks for 573 disc
and 148 DLC cars, including the 153 per-sequence shader XMLs. Of 53 cars with
multiple bases (21 FH1, 32 FM4), 154 distinct main names have 153 LOD0 counterparts
counted per car. Both members change on these 16 cars, neither on the other 705.

| Game | Changed main and LOD0 |
| --- | --- |
| FH1 | `DOD_ChallengerSRT8392_12`, `FER_599XX_10`, `FER_FXX_05`, `FOR_SVTRaptor_12`, `FOR_ShelbyGT500_13`, `KOE_Agera_11`, `SSC_UltimateAero_10` |
| FM4 | `AH_3000_65`, `CHE_BelAir_57`, `JEE_Wrangler_12`, `MIN_Clubman_11`, `MIN_JohnCooperWorks_09`, `PON_TransAmGTA_87`, `PON_TransAm_73`, `SMA_ForTwo_12`, `VW_KarmannGhia_67` |

Fifteen previously picked plain. Of the two cars without plain, `PON_TransAm_73`
changes from sorted `nodamagegreen` to `nodamageredb`, while `CHE_CamaroZ28_79`
already picked `nodamage_blue`.

### Source finishes and the playable palette

`paint.forza_colours` takes the stripe from `StripeColors` on **both** Ordinal and
Sequence, and the body override from that car's `ColorShaderSettings<Sequence>.xml`.
Two rows with equal swatch and metallic flag can still differ in base, stripe, or
resolved body parameters. The race program ignores stripe overrides
([forza-decal-re.md §10](forza-decal-re.md), FM4 0x82407bbc and FH1 0x82543894).
Of 4,526 rows, 4,522 distinct finishes survive, up from 4,304 on the old path.
All 218 additional finishes are on 35 multi-base cars. The four repeats are on
`FIA_ShowCase500AbarthSS_10`. All 668 single-base cars retain their finishes.

`pick_colours` prefers equivalent finishes on the bound sheet, keeping other body
finishes without applying foreign stripe colours. It restores sequence order before
the 16-entry SPSR limit. The 4,228 playable choices keep the same ordered RGB and
metallic values on every car. Twenty choices gain stripe overrides across
`FER_599XX_10`, `AH_3000_65`, `CHE_BelAir_57`, `JEE_Wrangler_12` and
`VW_KarmannGhia_67`. Three more cars change representative sequence only
(`CHE_CORVETTEGSC_10`, `CHE_CorvetteGS_10`, `FOR_ShelbyGT500_13`).

FH1 ordinal 1397 (`KOE_Agera_11`) has seven bases and `HasRaceLivery=1`. Its first
row predicts `nodamage_darkGrey` and `PaintScale=0.75`. Re-extraction changed the
main SHA-256 prefix from `e805d39980477e5e` to `0c27facad3291625` and selected
`fe943b8c405e95c6` for LOD0. Both sheets have blue accents. The paired front
three-quarter renders show a small change along the hood stripes, below the region
reporting threshold. The Challenger gains black stripes, the Mini a white roof,
and the Raptor its bed graphic. The Raptor rear plate also moves up 0.221 m (#1306).
BMW M3 E30 and Mazda RX-7 control vehicle chunks were byte-identical.

Phase 3 remains open under #1209. DSF 1.04's live MARP override at
0x899450–0x89945b accepts types 1 and 3, skipping type 9 texture UIDs. Non-default
choices still share the first sheet. The Agera keeps live body paint because
using stock texture RGB for every choice would bake one colour into all seven.

## Technique mapping (`forza_materials.TECHNIQUES`)

| Technique | Forza atlas | Kind | Role | DSF material |
| --- | --- | --- | --- | --- |
| `body`, `body_2` | `nodamage` (alpha 0) | textured | paint | shared PAINT, UV0 on shared paint block (`lights.md`) |
| `window` | `nodamage` | textured | glass | shared GLASS |
| `glass`, `lights_glass`, `lights_gls_noemit` | `Lights` | textured | glass | shared GLASS, except over lamps (#160): plain `glass` omitted (#163), textured covers baked into lamp texels (#164, `lights.md`) |
| `black_glass` | `nodamage` | textured | trim | shared TRIM |
| `black`, `frame`, `bottom`, `plastic2`, `weatherstrip`, `matte_colors`, `misc`, `rubber_trim`, `bumper_frame`, `undercarriage`, `race_kit_red` | `nodamage` | mostly swatch | trim | shared TRIM (`--swatch-trims` uses Chassis). Visible `trim_art.BASE_RGB_TRIMS` use the atlas for pictures and colour cells for flat colours or gloss ("Trim artwork", "Gloss") |
| `chrome`, `chrome_2`, `chrome_3`, `chrome_bump`, `lights_chrome` | `nodamage` / `Lights` | textured or swatch | chrome | `GLOBAL_LOD_Chrome` (full), `GLOBAL_Chassis_Chrome` (exterior) ("Chrome trim") |
| `carbon_fiber` | global | tiling | trim | shared TRIM |
| `interior` | `nodamage` | textured | textured | host **Chassis** (stride 28) |
| `emblem` | `nodamage` | textured, alpha-tested | textured | host Chassis or gloss copy of Lights ("Gloss"); transparent triangles dropped |
| `badge` | `nodamage` | alpha-tested | textured | transparent triangles dropped; partially hidden quads cut out ("Badge plates") |
| `taillight2S`, `tail_light`, `reverse_light`, `textured_reflector`, `indicator_left/right`, `hidhead`, `oldhead`, `slorange`, `drlwhite`, `detail_glass_red`, `detail_glass_clear` | `Lights` | textured | textured | host **Lights** (stride 32, UV1 = UV0); `detail_glass_*` bakes lamp behind it (`lights.md`) |
| `fogred` | `Lights` | swatch | textured | host Lights, solid cell |
| `tire` | global | tiling | tyre | shared TYRE (unwrapped onto vanilla tread/sidewall, `wheels.md`) |
| `rim`, `chrome_rim`, `outer_rim`, `inner_rim`, `wheel_black`, `wheel_emblem` (`wheel`) | `wheel.xds` | textured / swatch | textured | host **Chassis** or gloss copy of Lights in wheel MODL part (`wheels.md`) |
| `blur_rim`, `blur_lip`, `chrome_blur_*` (wheel) | — | — | skip | dropped on wheel models (`classify_wheel`; DSF speed-blur disc replaces them) |
| `blur_rim`, `blur_lip`, `chrome_blur_*`, `missing` (body) | — | — | trim | `CCarBodyModel` replaces wheel-blur techniques with `missing` (opaque flat dark trim, #431) |
| `liveryBadge` | baseSampler | nodamage | conditional cutout | Stock race artwork on a single factory atlas. Other slots stay unbound (including the multi-atlas Agera). See [factory liveries](forza-decal-re.md#10-factory-liveries-1201). |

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
contour, Douglas-Peucker simplification (`CUT_TOLERANCE = 0.5` source texels at LOD 0–1, the
discrete mask's half-texel sampling width; scaled at coarser Forza LODs by `_lod_scales`, each
car's own non-alpha-tested body mean triangle edge-length ratio relative to its finest positive
LOD — median `1.33x` / `1.78x` / `2.27x` / `4.54x` at LOD 2 / 3 / 4 / 5 across 721 cars), ear
clipping with hole bridging, and clipping to the source triangle so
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
| Old (`0.2`, `8`, `0.75 * max(1, lod - 1)`) | 591 / 585k / 15.4 / 657.7 (`FER_330P4_67`) | 697 / 761k / 31.6 / 554.6 (`AUD_2_SportQuattro_86`) | baseline (0 full, 0 ext step-downs) |
| PR #683 (`0`, `1`, `0.5 * max(1, lod - 1)`) | 632 / 1,227k / 39.1 / 864.8 (`FER_330P4_67`) | 700 / 942,842 / 38.9 / 654.4 (`AUD_2_SportQuattro_86`) | **0 full** est. (max `DEL_DMC12_82` `0x27a888`; shadow-5 included: 1,003,297 tris, med 41.2 / max 658.0 KiB); 49 ext projected to step `chase_cabin` |
| **Derived (`0`, `1`, `0.5 * _lod_scales`)** | same as above (LOD 1 scale = 1.0) | 700 / 1,054,469 / 44.0 / 669.7 (`AUD_2_SportQuattro_86`) | **0 full** est. (max `DEL_DMC12_82` `0x27bf3e`, 16.2 KiB headroom; shadow-5 included: 1,118,172 tris, med 45.8 / max 673.5 KiB) |
| Constant `0.5` (no LOD scale) | same as above | 700 / 2,163k / 94.6 / 1,451.4 (`AST_DBR1_58`) | **4 full** (`AST_DBR1_58` +464 KiB -> `4:4,8:5,16:5` no rotors; Sport quattro +102, Country Squire +48, DMC-12 +45 KiB -> `4:4,8:4,16:5` no rotors) |
| Exact `0.0` (no simplification) | 632 / 2,127k / 65.1 / 1,485.1 (`AST_DBR1_58`) | 700 / 3,867k / 172.8 / 2,492.0 (`AST_DBR1_58`) | **6 full** (up to +1.5 MiB), **110 ext** |

Engine limits (`spool-limits.md`): cutout replaces triangles in place so NONR (`0x6D000`/`0x1000`),
DRSP children (`1100`), graphics pool (`1872`/`32768` nodes), and draw queue (`16384`/frame) add 0;
max badge vertex delta is 23,483 (`FER_330P4_67`, well below 16-bit 65,536, and `add_geometry`
splits at 65,533). The binding build check is `port_car.STATIC_READ_BUFFER` (`0x280000`), which
rules out `tol = 0.0` and constant `0.5` at far LODs. Forza's own non-alpha-tested body meshes
coarsen in mean triangle edge length (`_lod_scales`, 721 cars, all 721 have LOD 1) by:
- LOD 2: min `1.05x`, p10 `1.25x`, median `1.33x`, p90 `1.42x`, max `1.69x`;
- LOD 3: min `1.20x`, p10 `1.60x`, median `1.78x`, p90 `1.95x`, max `2.21x`;
- LOD 4: min `1.72x`, p10 `2.10x`, median `2.27x`, p90 `2.48x`, max `3.96x`;
- LOD 5: min `1.70x`, p10 `2.76x`, median `4.54x`, p90 `5.36x`, max `6.38x`.

Scaling `CUT_TOLERANCE` by each car's `_lod_scales` replaces the fitted `max(1, LOD - 1)` multiplier
as an explicit zero-constant geometric approximation: Forza carbin stores no per-car LOD switch
distances, and even where Forza decimates badge triangles across LODs (e.g. `AST_DBR1_58`
`body/badge` drops from 258 triangles at LOD 1 to 153 at LOD 3 and 117 at LOD 4), the remaining
quads still sample full-resolution atlas texels; scaling the source-texel contour tolerance linearly
with Forza's own non-alpha-tested body mean edge-length ratio coarsens baked badge outlines at the
car's linear mesh decimation rate without fitted constants. It keeps all 721/721 full entries under
`STATIC_READ_BUFFER` (0 step-downs, 0 rotor losses), leaves LOD 0/1 cutout geometry identical, and
lowers far-LOD texel-centre error across 6 badge cars (`PEU_205T16_84`, `PON_TransAm_73`,
`FOR_MustangBOSS429_70`, `NIS_370Z_10`, `AST_DBR1_58`, `DEL_DMC12_82`): LOD 3 FN `2.05% -> 1.70%` /
FP `1.82% -> 1.73%`, LOD 4 FN `3.12% -> 2.14%` / FP `2.86% -> 2.09%`. Across all 721 cars (including
the 8 cars that exercise Python rectangle fallback), 698 change at LOD 3–5 (680 at LOD 3, 674 at
LOD 4, 245 at LOD 5 by changed output triangles; max full-entry growth including shadow `+73.9 KiB`
on `SHE_CobraDaytona_65`, max reduction `-6.7 KiB` on `NIS_Leaf_11`; `LOT_EvoraType124_10` grows
`+7.4 KiB`).

### Badge plates: fitted-rule audit (2026-12-16)

`convert/cutout.py` audited against AGENTS.md (classes as in `wheels.md`):

| Rule | Value | Class | Note | Issue |
| --- | --- | --- | --- | --- |
| `ALPHA_PASS` | 128 | derived | Forza's alpha test drops texels under half alpha | |
| Marching squares, ear clipping, barycentric vertices | — | derived | exact passing-texel geometry on source surface | |
| `CUT_MIN_HIDDEN` | 0.0 (`passed < inside`) | derived | Forza's alpha test hides every texel `< 128`; every partially-hidden triangle is cut (#530) | |
| `CUT_MIN_TEXELS` | 1 | derived | cut any triangle with `>= 1` passing and `>= 1` hidden texel centre inside (#530) | |
| `CUT_TOLERANCE` | 0.5 texels | derived | half-texel sampling width of marching squares on the 1-texel lattice (0.10% FN vs 1.28% at 0.75; `tol = 0` pushes 110 ext / 6 full past `0x280000`, #530) | |
| Far-LOD tolerance scale (`_lod_scales`) | `mean_edge(lod) / mean_edge(ref)` (non-alpha-tested body) | derived (geometric approx.) | zero-constant per-car linear coarsening of Forza's own LOD meshes relative to finest positive LOD (median 1.33 / 1.78 / 2.27 / 4.54x at LOD 2–5 across 721 cars; 0/721 over `0x280000`, #530) | |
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
  `lights_chrome`, `badge_chrome`, plus `chrome*` prefix after blur/badge rules) maps to `GLOBAL_LOD_Chrome`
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

**Confirmed-static (#508).** The effect tables below give 21 trim techniques that bind
`baseSampler` (excluding the depth pass `ZOnly`). Only 18 fetch RGB. The other three
fetch a stripe mask from alpha. `engine` and `cage` qualify. `bottom*`, `undercarriage`,
`black*` and the mirrors do not. The plate converter replaces `numberplate` only
(`plates.FORZA_PLATE_TECHNIQUES`). The separate FH1 shader `numplate` samples Lights, so
neither plate shader qualifies. There is no substring filter. Unknown bindings stay on
shared trim. A shader that uses a different sampler still needs its own material mapping.

**Binding audit (#508, base `ef2947f8`).** For each cached main carbin, use
`forza2dsf.load_car` with its adjacent game database, retaining stock body
subsections at LODs 1–5. Count the two versions of `LAM_MiuraP400_67`
separately. There are 170 FH1 and 552 FM4 records, 721 unique names,
260,222 subsections and 33,319,025 triangles. Compare each technique with
the first colour pass in its game's `shaders_v16.fxobj`, the defaults in
`Shared.zip` and the car's `ShaderSettings.xml`.

- The four exterior chrome techniques present are `chrome` (17,183
  subsections), `chrome_2` (2,696), `chrome_3` (16) and `badge_chrome`
  (29). All 19,924 already resolve to chrome on 720 records. Only 861
  subsections override both chrome constants, 728 only `CubeScale`,
  199 only `ChromeDiffuseScale` and 18,136 neither. The shader declares
  both even when the default diffuse scale is zero. `SpecularColor` also
  occurs on plastics and matte surfaces. No stock body technique contains
  `metal`, `alum` or `steel`. The effect's `smooth_metal` reads the cockpit map.
- `plates.FORZA_PLATE_TECHNIQUES` matches 122 `numberplate` subsections
  on 13 FH1 cars. A substring test also matches 211 `numplate` subsections
  (3,509 triangles on 70 FH1 cars), all lamp draws. There are no other
  matches. In FH1 PS `0xcb9f4`, `tfetch r2.zxyw, r0.xyx, tf1` reads
  `LightsSampler` and `dynamicLights2.x` multiplies `r2.w`. This alpha
  controls light emission. Neither plate technique samples body artwork.
  FH4 supplies a textured `dsf_trim_art~numplate` lamp cue directly in
  `fh4.lamp_role`. It retains its source tag for the plate planner.
- The two caches supply all 20 techniques in `trims.settings` for every
  record. Together with `decals.TRIMS` and `decals.CUTOUT`, these leave
  three subsections to resolve in the exterior trim pass when the
  binding check runs first (previously 151,484 across LODs 1–5).
  Only two are eligible in `prepare_body`,
  both FH1 `ALF_8C_08` at LOD 5 (`taillightL/rotor`, 10 triangles,
  and `taillightR/rotor`, 8). The FM4 `POR_911Turbo_82` LOD 2
  `undercarriagea/rotor` uses tiling UVs. The plate planner and cockpit
  shell still call `classified_body` for the native techniques.
- The old exclusions are independent of visibility. At LOD 1, take
  `bottom`, `undercarriage`, black and mirror triangles together as the
  probes for `seen_from_outside`, with the intact stock body as occluder.
  It accepts 11,565 of 19,176 `bottom` triangles on 330 records and
  613,430 of 1,397,344 `undercarriage` triangles on 713. They still need
  `BottomColor` and `UndercarriageSampler`. No stock body draw at any
  LOD uses `bottom_2`, `engine` or `cage`. The last two take the paint
  blend in `decals.TRIMS` when present.

**Chart identity (confirmed-static, #508).** In `carbin._decode_pool`,
the first eight vertex bytes are four signed 16-bit position components
including the scale. The next four are unsigned UV0 components divided
by 65535. Each subsection has one vertex pool and one UV transform.
Copies split for a normal or UV1 seam give identical decoded position
and UV0, the two inputs for locating a sample on the body. Compare those
five values directly within the subsection. Rounding to 0.0001 merged
different positions and up to seven distinct UV codes per axis into a
single corner. This joined otherwise separate charts in 361 textured
subsections on 156 records across all five LODs, all on techniques that
bypass the exterior split. The shared-index case and the split-normal
case still keep the whole picture together (#307).

**Replay against `ef2947f8`.** Check all 722 stock bodies for unequal
corners sharing an old grid cell and compare chart membership. Only
the 361 subsection splits above can affect classes. Of these, 354 are
on native trims that `decals.classified_body` can revisit. Replay the
affected car/LOD pairs (309 on 153 records), comparing the multiset
of section, source technique, triangle indices and output material
after visibility. There are 277 changed triangle tags in 24 subsections
on 17 cars. None moves to or from shared trim or chrome. The other
seven splits are on `decals.TRIMS`, which both passes skip.

The table gives the zero-based subsection index within the stock
section at each LOD, then the number of changed triangles. Unless
marked otherwise, a picture becomes a single RGB565 colour cell.

| Car | Section / technique | LOD [index] and triangles |
| --- | --- | --- |
| FH1 `CHE_CamaroSS_69` | body / plastic2 | 1 [4] and 2 [24], 48 detail to art each |
| FH1 `FER_F40_87` | hooda / frame | 2 [12], 2 |
| FH1 `FOR_MustangBOSS429_70` | body / plastic2 | 2 [24], 4 |
| FH1 `LOT_Exige240_06` | body / matte_colors | 1 [1] and 2 [21], 4 each |
| FM4 `AUD_3_R18TDI_11` | body / misc | 2 [14], 1 |
| FM4 `BEN_7_Speed8_03` | body / matte_colors | 1 [1], 12 detail to art and 1 detail to grey |
| FM4 `CHE_89_FLM09_10` | body / frame | 5 [53], 3 |
| FM4 `CHE_99_FLM09_10` | body / frame | 5 [54], 3 |
| FM4 `DOD_ChargerSRT8_06` | body / matte_colors | 4 [31], 4 |
| FM4 `DOD_ShelbyOmniGLHS_86` | mirrorL and mirrorR / matte_colors | 4 [11], 5 per mirror |
| FM4 `DOD_ViperCC_03` | skirtLa and skirtRa / misc | 1 [2], 4 per skirt |
| FM4 `HON_CivicTypeR_07` | body / plastic2 | 5 [57], 6 |
| FM4 `NIS_Sentra_07` | bumperFa / matte_colors | 4 [26], 2 |
| FM4 `OPE_Speedster_04` | body / misc | 1 [2], 4 · 2 [18], 2 · 3 [37], 2 |
| FM4 `PON_FieroGT_88` | body / plastic2 | 2 [12], 55 · 3 [22], 47 |
| FM4 `POR_Panamera_10` | body / frame | 1 [3], 4 |
| FM4 `VAU_InsigniaVXR_10` | bumperFa / misc | 3 [19], 3 |

These are the classes when each level is requested. The standard
1/3/4/5 selection accounts for 161 of the 277 triangles. The plate
planner reads these tags at LOD 1 only. Host-free plate reports match
for all six cars with changed LOD 1 tags, plus `DOD_SuperBee_70` where
visibility rejects both changed hood triangles. Reviewed the source
footprints of all 24 subsections and both ends of each plate plan.
In paired host-free builds of the Camaro, Exige, #89 FLM09, Civic and
`ALF_8C_08`, archive lint found no problems and `render_compare diff`
found identical drawn data on all five, including their cockpit entries.

**Retired diffuse fallback and texel scale cap (#508 Part 2A, confirmed-static).**
`GLOSS_ATLAS_FALLBACK` (`rubber_trim`, `rubber_trim_2`, `bumper_frame`) is retired
from `trim_art.py` in favour of derived `PROCEDURAL_TRIMS` swatches, and
`TEXEL_SCALE_MAX = 4.0` is retired from `forza_materials.texel_scale()`.

- **Shader bindings (`shaders_v16.fxobj` + `Shared.zip`):** In FH1 `0x89034` / `0x897a8`
  and FM4 `0x1c1a0`, `rubber_trim` and `rubber_trim_2` (0 occurrences across all 721
  cached cars) blend `DiffuseColor` (`Normal.xml` `0.15` -> sRGB `(38, 38, 38, 255)`,
  overridden per car by `ShaderSettings.xml`) with dirt and never fetch `baseSampler`
  (`nodamage.xds`). In FH1 `0xd9050` and FM4 `0x3ad10`, `bumper_frame` fetches
  `BumperFrameSampler` (`bumper_frame.xds`: `512x512` DXT1, `196,660` bytes, fetch
  dword `0x840000FE` = Xenos PWL gamma RGB / linear alpha, byte-identical in FH1 and
  FM4, SHA-256 `e015fc8683d678efbe2dbba306638659db456ebc3e926b82ded7de73dc1a05bf`),
  with no diffuse colour or scale parameter in `Normal.xml` or any car's
  `ShaderSettings.xml`.
- **Derived procedural swatch fallback when shared trim media is absent:** Complete
  builds render `rubber_trim` and `bumper_frame` directly via native exterior shaders
  (`trims.py` / `decals.py`), so `split_trim_art` skips them via `native`. When
  shared trim media is omitted in a cache-only build (`port_car.extract_trim_media`),
  `trim_art.split_trim_art` routes visible `PROCEDURAL_TRIMS` triangles to explicit
  derived-colour swatches (`fm.with_colour` / `fm.technique_colour`, `#616161` =
  `(97, 97, 97, 255)` for `bumper_frame`, `#262626` = `(38, 38, 38, 255)` or car
  `DiffuseColor` for `rubber_trim*`) without sampling `nodamage.xds`, preserving
  exterior gloss via `Texturing._plan_gloss`. Verified on `fm4/AUD_RS2_95` with
  `trim_media/bumper_frame.xds` omitted (LODs 1/3/4/5): `115` visible `bumperFrameF` /
  `bumperFrameR` gloss triangles at `(97, 97, 97, 255)` vs `10` `nodamage.xds`-sampled
  gloss triangles on `263cec72` (and `0` if `PROCEDURAL_TRIMS` were simply skipped).
- **Cockpit shell `bumper_frame` (`cockpit/geometry.py`):** Under Xenos PWL decode
  (`xds.decode_rgba` + `_pwl_gamma_to_linear`), `bumper_frame.xds` has linear RGB mean
  `[0.119136, 0.119537, 0.119382]` (`PIL` DXT1 `[0.119577, 0.120266, 0.119824]`),
  both rounding to sRGB `BUMPER_FRAME_COLOR = (97, 97, 97, 255)`. Returning it in
  `_procedural_flat_colour` stops cockpit exterior shells from sampling `nodamage.xds`
  for `bumper_frame` (`rubber_trim` already used `DiffuseColor`).
- **Uncapped `texel_scale()` (`forza_materials.py`):** Forza's trim and paint shaders
  multiply directly by `PaintScale` / `PristinePaintScale` with no `4.0` upper clamp
  (matching `trims.py`, `decals.py`, and `wheels/_rotor_texture.py`), and
  `linear_to_srgb` already clamps output to `[0.0, 1.0]`. Across all 721 cached Xbox
  cars (`3,927` `(car, technique)` `ShaderSettings.xml` entries), **27** raw
  `PaintScale` / `PristinePaintScale` entries exceed `4.0`, of which **18** produce
  effective `texel_scale() > 4.0`: 16 `interior` `PristinePaintScale` (`4.597..28.0`),
  `fm4/POR_2_911GT3Cup_08` `misc` (`PaintScale = 4.821`), and `fm4/TOY_Aygo_11`
  `rotor` (`PaintScale = 5.0`, 0 body subsections); the other 9 raw entries set
  `PaintScale` on techniques where `texel_scale()` does not read `PaintScale`
  (`rim`/`rim_v2` x4, `lights_glass` x2, `tail_light2`, `fogwhite`, `reflector`).
- **721-car Xbox survey (`263cec72` before vs after) and paired 5-car builds:**
  `0/721` plate placement diffs (`plates.plan`) and `0/721` exterior
  `decals.prepare_body` diffs (LODs 1/3/4/5) with complete `trim_media`. Evaluating
  candidate cockpit-shell `derived_flat_colour` values before shell selection and
  visibility culling changes `787` `bumper_frame` subsections across `430` cars
  (replacing `nodamage.xds` samples up to `(251, 251, 251)` / livery green
  `(144, 177, 87)` with `(97, 97, 97, 255)`), `5` `misc` subsections on
  `fm4/POR_2_911GT3Cup_08` (unclamped `4.821`), and `0` `rubber_trim` colours;
  `fm4/POR_914_70` has real LOD-0 atlases, so `interior.py` (`cf.lod0_atlases and
  fm.is_cockpit_cabin(s.name)`) excludes its `seatR` (`interior` `5.0`) from the
  cockpit shell and flat-material map. On cockpit carbin LOD-0 subsections, raw
  `derived_flat_colour` calls also change on `fm4/POR_2_911GT3Cup_08` (`a_pillar/misc`)
  and `fm4/MAS_300S_57` (`a_pillar/interior`), but both are textured and do not enter
  `_collect_flat_colours`'s flat-material map (`0/721` cockpit LOD-0 flat-map diffs).
  Paired 5-car host-free builds (`POR_2_911GT3Cup_08`, `MAZ_RX7SpiritR_02`,
  `LAM_Countach_88`, plus controls `FOR_MustangBOSS429_70` and `DEL_DMC12_82`) pass
  archive lint with `0` problems on all 10 packages; `render_compare diff` reports
  `1 changed (0 drawn differently, 1 alike), 4 unchanged` (`POR_2_911GT3Cup_08`
  `2.718 -> 2.718`, `0` exterior region changes; the other 4 cars are byte-identical
  after visibility culling removes unseen `bumper_frame` triangles from their shells).

`trim_art.split_trim_art` visits textured and swatch subsections before atlas planning.
The discrete upper-hemisphere view direction grid (`VIEW_AZIMUTH_STEP = 45`,
`VIEW_ELEVATION = 35`) remains `TODO(fit, #508)`.

**Exact BVH ray-triangle visibility (#508 Part 3, confirmed-static).** Replaced
`trim_art.seen_from_outside`'s 2 cm orthographic depth-buffer rasteriser (`VIEW_PIXEL = 0.02`,
`VIEW_SLACK = 0.02`, `0.25` corner pull-in, `3x3` hole fill) with exact front-facing
ray-triangle occlusion over the cardinal-first 17-view grid using the four exact 1-to-4
midpoint-subdivision centroids `(cent, 0.5 * (corners + cent))`, `t_min = RAY_EPS = 1e-3`
(matching `damage.exposed.RAY_EPS`), `two_sided=True`, and `nrm @ d > 1e-3` (Forza carbin
CCW geometric-vs-vertex normal agreement across nonzero LOD 1 trim samples is `99.97%`:
`766` negative dots among `2,836,186` nonzero samples). Static occluders share a cached
`BodySkyBvh` handle across `split_trim_art` and `damage.exposed._seen_zone_triangles`
(`_BvhCache` wraps each entry in a thread-safe ref-counted `_BvhEntry` lease so concurrent
cache misses, evictions, and `.clear()` never close an in-use native handle); optional
`extra_occluders` query a temporary BVH only on rays that miss the static BVH. Pure-Python
fallback (`DSFFORZA_NO_ACCEL=1`) reuses `forza2dsf.vertices._build_sky_bvh` with
conservatively padded AABB slabs (`1e-7 * max(1, |lo|, |hi|)`) and an exact IEEE-754
Möller-Trumbore leaf tracer (`15` real Xbox cars, `31,866` triangles, `0` mismatches against
native ABI 17). Also fixed axis-parallel boundary slab rejection in
`tools/accel/src/body_sky*.cpp` (ABI 17 unchanged) and `forza2dsf/vertices.py`'s Python
`body_sky` fallback: triangle/node AABBs now include the same `1e-7 * max(1, |lo|, |hi|)`
margin, and `safe_inv_dir` / `_safe_inv_dir_vec` preserve IEEE-754 `±inf` reciprocals
instead of truncating `d == 0` to `±1e18` (fixing false node pruning on symmetric `x = 0`
car centrelines). Also fixed equal-dot straddling faces in `damage.exposed._retag_or_drop_by_rays`
(`miss_d < best_panel[...]`) and excluded glass ceramic frit (`black_glass*`, FH1 `0x956e8` /
`0x95e20`; `vertices.py` `#1026`) from under-panel zone tagging in `split_exposed` (keeping
`hood*`/`trunk*` underside handling untouched).

- **721-car Xbox survey against `757e5d32` (LODs 1/3/4/5):** `classified_body` changed on
  `721/721` cars (`3,508,925 -> 3,126,165` moved trim triangles, `-382,760` hidden/back-facing
  faces no longer passed by 2 cm slack). `damage.exposed.split_exposed` changed on `716/721`
  cars (`384,975 -> 434,494` exposed triangles, `+49,519`; `seen`-dropped `508,883 -> 454,186`;
  `black_glass` zone-tagged triangles `10 -> 0` with `native_floor`, `9 -> 0` without).
  `plates.plan` moved `7/721` Xbox plates (`CHE_CamaroZ28_70`, `NIS_Micra_11`, `FOR_GT40_66`,
  `FER_F50GT_96`, `FIA_595_68`, `MCL_F1_93`, `DOD_Coronet_67`) and `0/759` FH4 plates.
  On an isolated 20-car single-process benchmark on `ocean`, `seen_from_outside` sped up
  `3.73x` (`3.352 s -> 0.898 s`), `split_trim_art` `3.11x` (`9.478 s -> 3.044 s`), and
  `split_exposed` `2.31x` (`11.197 s -> 4.847 s`).
- **FH4 check against `757e5d32`:** Across a 61-car FH4 sample, `split_exposed` zone-tagged
  `black_glass` frit dropped from `59 -> 0` triangles (fixing `JAG_FTypeCoupe_15` and
  preventing a `-y` frit regression on `LAM_LP7004_12`). `FH4:FER_458Speciale_15` built
  host-free with `0` lint problems and a byte-identical `.chnk` (`0` exposed tris before/after).
- **Paired host-free builds (`757e5d32` before vs after, 11 Xbox cars + `FH4:FER_458Speciale_15`):**
  All 12 cars pass archive lint (`0` problems). `render_compare diff` on the 11 Xbox cars
  reports `6 alike` (`FER_512TR_91`, `MER_63_SauberC9_89`, `BMW_M5_12`, `DEL_DMC12_82`,
  `FOR_SVTRaptor_12`, `PEU_308GTI_11`) and `5 drawn differently`: `AMC_JavelinAMX_71` removes
  leaked grey under-bumper chassis projection on the intact front valance; `NIS_Micra_11`
  moves its front plate from inside the lower grille onto the painted bumper bar;
  `FOR_GT40_66` straightens its tilted rear plate (`-0.4 -> -0.001`); `FER_F50GT_96` flattens
  its rear plate tilt (`0.121 -> 0.022`); and `CHE_CamaroZ28_70` (`0.251 -> 0.113`) moves its
  front fallback plate off the grille onto the lower chin valance, but direct LOD 1 mesh rays
  show `14.3%` of the moved front plate is unbacked within `100 mm` (including its bottom
  edge) vs `0%` before (tracked as a plate-fallback follow-up in #1297).

**Chart alpha (#508 Part 2B, confirmed-static).** Rechecked both Xbox
`media/shaders/cars/shaders_v16.fxobj` technique tables and first colour passes
with `tools/re/fxl.py`. See **Forza's trim shaders** for addresses. Sample every
interior texel centre, falling back to corners and centroid for subpixel triangles.
An empty footprint stays shared. The former half-coverage rule discarded 44,326
RGB-only and 12,978 frame triangles at LOD 1 in the 722-record audit above.

- `misc`, both plastics, both embossed plastics, `matte`, both `matte_colors` and
  `rotor` fetch only RGB. Even a white texel at alpha zero contributes its scaled RGB.
  For example, FH1 `misc` fetches `r6.xyz_`, FM4 `misc` fetches `r7._xyz`.
- `frame` (FH1 0x8afd8, FM4 0x1cb68) fetches `r8.xyzw`. On the straight-alpha
  branch, `mul r8.xyz_, r8.xyzz, r8.w` precedes the pristine scale. Follow the
  same branch as the native `trims.surface` path. The b129/b134 bypasses in the
  shader table below remain runtime-dependent. Multiply linear RGB by alpha/255
  and then by `PristinePaintScale` before clamping and encoding once. White at
  alpha 64 and scale 2 gives sRGB 188, whereas alpha zero always gives black.
- The five paint blends and `defrost_lines` stay with `decals.TRIMS` and
  `decals.CUTOUT` even without shared trim media. The latter shader also has a
  premultiply branch, but needs the cutout pass. The tint lerp on `caliper` and
  `hub` needs a separate brake binding. Neither occurs in the 721 main bodies.

`chart_rgb` supplies classification, triangle means and picture sheets. Key a
picture by operation and stored scale so the same UV can also serve a badge or
paint. Mark the evaluated sheet and swatches opaque before atlas filtering. This
preserves white RGB through the plain-paint check in both renderers. Gloss sees
the same green, and DSF still derives the specular mask from the final colour.

**Paired check against `c359067c` (721 Xbox cars).** At converter LODs the
native `prepare_body` material and index streams matched on every car.
`classified_body` changed on 401 cars, from 2,953,288 to 3,027,106 moved trim
triangles. The same streams came from `prepare_body` without `trim_media` for
all 721 on each side. In the separate no-media builds, 704 cars changed drawn
data, 17 chunks matched byte for byte, and summed VEHC grew by 2,002,944 bytes.
Both 721-car merge plans passed lint. Atlas layout can change even when the
chart classes stay the same because the evaluated sheets have distinct keys.

In the native host-free planner, five centres changed and the Skyline changed
tilt and depth only. The GTV6 changed only its reported mixed-surface share.
Matched renders of the six physical changes had zero changed pixels outside
the union of the plate silhouettes in the affected end views at 1792 x 1008.
The MC12 Corsa rear plate moved down 50 mm over the red grille strip (#1284).
See the Part 2B PR for crops and individual mounting checks.

**One decision per UV chart.** Classify the evaluated samples using the four
significant digits stored in material and atlas
keys. For example, green 104 and 105 both give 86 at 0.666666, but give 86 and 87
at the stored 0.6667, two distinct green endpoints. For a solid DXT1 or DXT5 colour block, the endpoint inset in
`formats.dds._colour_blocks_chunk` is zero. Each endpoint channel is
`(c * max + 127) // 255`, with maxima (31, 63, 31). A single solid cell can encode all
the samples at that precision exactly when the channel minima and maxima give the same
endpoint. This compares destination solid colours. It makes no assumption that the
source texture lacks interpolation or compression artefacts.

- Distinct endpoints need the atlas. This keeps the bars of a grille and the F40's
  engine picture together even across triangles that cover only one colour. As in
  `Texturing._art_swatch`, round the mean scaled colour. A picture whose mean maps to
  the shared trim cell is `dsf_trim_detail`, otherwise `dsf_trim_art`. Both stay
  textured in `fm.resolve` even when the visible subset is smaller than the source
  swatch cutoff. For example, the 31 detail triangles split from `ALF_GTA_65`
  `body/frame` cover 1.883 by 0.330 reference texels.
- Flat charts get separate `dsf_trim_grey` subsections for each distinct solid
  colour. A swatch uses one colour for the subsection. For a match to the
  shared block (R 24 replicated to RGB, endpoint 3/6/3), leave the triangle on shared
  trim unless gloss requires a cell (`dsf_trim_gloss`). Every moved subsection retains
  the source technique for `Texturing._plan_gloss`.
- None of the 21 trim shaders has `ChromeDiffuseScale`. The old metal name test matched
  `smooth_metal`, which samples the cockpit atlas. Grey `misc` and `frame` now retain
  their own diffuse scale and gloss instead of receiving chrome's reflection at every
  angle. Actual chrome techniques still use DSF chrome.
- The existing `ART_MIN_SCALE_SHARE` budget in `dsf_materials` compares uniform scale to
  the layout with all pictures flattened, before resolution floors. Below 90%, it tries
  flattening detail first, then all pictures, one cell per subsection. The 90% policy is
  unchanged.

**Vanilla check.** Sample UV0 centroids of triangles on `GLOBAL_Chassis_Simple(_LOD1)`
in both full and exterior entries of 150 vanilla vehicles (shared chassis texture
`00122b73d1fa1227`). Among footprints under two texels across, R 20, 24, 2 and 8 account
for 20.5%, 17.5%, 14.5% and 11.4% of area. R 24's neighbours are 21 and 26. Nearest
vanilla grey alone would ignore chroma. Comparing the encoded RGB endpoints also
distinguishes a coloured swatch from grey, and avoids a fitted brightness cutoff.

**Roster check (#508, exterior LOD 1).** Load each of 721 cached cars (175 FH1, 546
FM4, preferring FH1 for duplicate names), cut alpha-tested meshes, split trim and
run `Texturing.plan` on the body without wheels or the lens bake. Compare to
`8f0fbdd6` by section, material and index list. 720 layouts change. The remaining
`ASC_KZ1R_12` has all 2,786 RGB-fetching candidates rejected by the sample/alpha test.
All textured and swatch trim inputs resolve to nodamage. No Lights-family trim,
`engine` or `cage` reaches the pass at this LOD. `misc2`, `matt_colors`,
`rubber_trime` and other names absent from the effect tables have no proven binding.

For the RGB-fetching techniques alone, before visibility, 17,865 textured charts
vary at solid-block precision, 30,297 are flat colours different from shared
trim, 628 match it and 576 match but need
gloss. The corresponding flat swatch counts are 2,931, 47 and 44 subsections.
The existing `fm.resolve` swatch rule is a limitation here. In 256 swatch
subsections on 118 cars the opaque samples span more than one endpoint, but the atlas
planner still assigns one colour. Across both kinds 59,460 triangles fail the
sample/alpha test. The following counts include the deferred gloss swatches,
after visibility and before applying the atlas budget.

| LOD 1 triangles | Before | After |
| --- | ---: | ---: |
| Picture (art + detail) | 242,173 | 467,553 |
| Flat colour | 88,072 | 1,667,942 |
| Gloss fallback class | 1,154,479 | 67,296 |
| Inferred chrome | 106,653 | 0 |
| Total moved off shared trim | 1,591,377 | 2,202,791 |

The gloss class alone does not count gloss on pictures and other colour cells.
The planner assigns gloss to 1,365,190 then 1,451,155 trim triangles. For
`rubber_trim` the counts are 290,125 on 646 cars then 291,949 on 647 cars.
For `bumper_frame` they are 1,914 then 1,960 on 232 cars. Neither count decreases
on any car. `POR_911Turbo_82` keeps 4,371 glossy rubber triangles and 11 glossy
bumper frame triangles. `ALF_GTA_65` keeps 910 glossy rubber triangles.

Median solid cells per car rise from 6 to 9. Final uniform scale drops on 251 cars,
stays equal on 341 and rises on 129. The median paired ratio is 1.000, the minimum
0.879 (`AST_V12Zagato_12`). The 90% check compares each car with its own flattened
layout before floors, so it cannot bound this ratio between versions. Flat fallback
goes from 550 subsections (28,029 triangles on 106 cars) to 1,084 (137,535 on 156).
83 cars gain a fallback and 33 lose one. Of 137 split pictures on 97 cars (13,500
triangles) that would have resolved as source swatches, 102 keep the picture and
35 become swatches only through this budget. None collapses before planning.

**Packing control.** Hold the final split, scaled samples and swatch colours fixed.
For each layout trial, group the triangle footprints by unscaled family before
`find_regions`, as though different scales could share the same source rectangles.
This tests packing only. An actual atlas needs distinct copies to draw the different
colours. The control flattens pictures on 186 cars. Separate scaled families add
8 fallback cars (all new relative to master) and avoid 38, with 148 common to
both plans. Merging rectangles can also waste space. Of the 83 new fallback cars,
75 still flatten pictures in the control.

The only new `render_compare` flag in the nine pairs is on `BMW_Z4GT3_10`.
Rear trim contrast drops from 2.72 to 1.77, 51% below the reference. The LOD 1
plan flattens 12 pictures (484 triangles), previously zero. Combining the
footprints still flattens all 12. The actual build with all body LODs, wheels
and lenses flattens 31 subsections, including both exhausts and rear bumper trim.

**Budget.** Estimate the change per exterior from each subsection's unique vertices
(28 bytes plain or 32 gloss/chrome) plus six index bytes per triangle and about
12 KiB per extra gloss material. Apply the delta to the 721 historical packed
exteriors. The largest projected MDXN is 2,617,428 bytes and VEHC 2,629,716 bytes.
No estimate crosses the MDXN limit (0x2c0000). One exceeds the static buffer (0x280000).
This omits alignment, subsequent mesh splits and merges, and changes in other parts.
Paired builds of the three highest estimates against `662384d8` confirm a new
chase-ring cabin fallback on `AST_VantageV600_98` (#578). The additional gloss copy
for `misc` takes the whole-cabin MDXN from 0x27c000 to 0x27f000 and VEHC from
0x27f000 to 0x283000. With the fallback it packs at 0x229800 MDXN, 0x22c000 VEHC.
`BMW_Z4GT3_10` and `ALF_GTV6_86` use the chase ring in both builds. The original six
pairs (Veyron, Crossfire, GTA, Cougar Eliminator, Volt and F40) retain the whole
cabin, with exterior MDXN changes of −4 to +16 KiB. All nine pairs pass archive
lint and their interior MDXNs stay unchanged.

**Confirmed-runtime, VM 2.** With palette 0, the Veyron's roof scoops and Crossfire's
wing strakes should retain their shading without the near-white sky reflection of
shared chrome. The Alfa GTA's white and green cloverleaf should remain a picture but
darken with the rest of `misc`. All three predictions hold in the paired deck and
left views in `vm2-20261216-063548` and `vm2-20261216-064141`. These are checks of
the conversion in DSF. They do not determine Forza's runtime texture gamma.

## Forza's trim shaders

Confirmed-static via Xbox 360 shader disassembly (`src/dsfforza/formats/fxobj.py`, `dsff fxobj`;
technique -> pass -> pixel shader through `tools/re/fxl.py techniques` / `dis`, #508).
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
- **Technique -> race pixel shader (#508; FH1 254 techniques, FM4 196; compare the first colour pass
  where present in each game).** Follow the shader's sampler bindings and constant reads.
  Normal.xml gives `misc` a `PaintColor` its shader doesn't have.

  | Techniques | FH1 / FM4 shader | `baseSampler` | Texel scale | Texel alpha |
  | --- | --- | --- | --- | --- |
  | `misc` | `0x86914` / `0x1a7ec` | yes | `PaintScale` (Normal.xml 0.25) | not read (`tfetch r6.xyz_`) |
  | `plastic`, `plastic2`, `embossed_plastic*`, `matte`, `matte_colors*` | `0xb3a30`, `0xb4b30`, `0xdf550`... / `0x32f70` | yes | `PaintScale` (0.75, 0.75, 1, 1, 1) | not read |
  | `rotor` | `0xe10c8` / `0x41178` | yes | `PaintScale` (FH1 0.6, FM4 1) | not read |
  | `frame`, `defrost_lines` | `0x8afd8`, `0xb535c` / `0x1cb68`, `0x34280` | yes | `PristinePaintScale` | RGB x alpha (skipped when the runtime bools b129 or b134 are set; the constant table names b1 `premultipliedAlpha`, b6 `psIsStockRaceCar`) |
  | `weatherstrip`, `race_kit_red`, `engine`, `cage` | `0x89f1c`, `0x85a3c`, `0x875c4`, `0x8815c` / `0x19870`, `0x1b4f0` | yes | `PristinePaintScale` | paint blend: `texel*a + PaintColor*PaintScale*(1-a)` |
  | `dullplastic` | `0xb425c` / `0x3388c` | RGBA | none (`PaintScale` scales `PaintColor`) | paint blend |
  | `mottled`, `cloth`, `cloth2` | `0xb5b90`, `0xb61c0`, `0xb67f0` / `0x34bb4` | alpha only | no RGB fetch | `tfetch r5.w___` (FM4 `r0.w___`), multiply by `StripeColor.w` to blend paint and stripe |
  | `caliper`, `hub` | `0xe0ab8`, `0xe1718` / `0x40a94` | yes | `PaintScale` | alpha lerps tinted RGB towards untinted RGB (`caliperTintColor`) |
  | `black` | `0x8adf4` / `0x1c9cc` | no | — | `BlackColor` (shader default 0.001, Normal.xml 0.2) x hemispherical light, no texture fetch at all |
  | `black_glass`, `black_glass_breakable` | `0x956e8`, `0x95e20` / `0x1f684`, `0x1fcdc` | no | — | no base diffuse, Phong specular + Fresnel reflection, conditional damage fetch on the breakable variant |
  | `bottom`, `bottom_2` | `0x81b48`, `0x82698` / `0x177c0` | no | — | `BottomColor` + reflection |
  | `undercarriage` | `0x831e8` / `0x18340` | no | — | `UndercarriageSampler` |
  | `rubber_trim*` | `0x89034` / `0x1c1a0` | no | — | `DiffuseColor` (Normal.xml 0.15) lerped to `DirtSampler` |
  | `bumper_frame` | `0xd9050` / `0x3ad10` | no | — | `BumperFrameSampler` |
  | `grille1/2(_alpha)`, `carbon_fiber*` | — | no | — | their own tiling textures |
  | `smooth_metal`, `rubber` | `0xa6c88`, `0xaa124` / `0x2a8bc`, `0x27ec0` | no | — | `CockpitInteriorHiSampler` (the cockpit atlas) |
  | `numplate` / `numberplate` | FH1 `0xcb9f4` and `0x7dad8` | no | — | `LightsSampler` (the Lights atlas) / `NumplateSampler` |
  | `chrome*`, `lights_chrome`, `badge_chrome` | `0x96898`... / `0x206a4`... | no | — | `ChromeDiffuseScale`, `CubeScale` (cube map at every angle) |
  | `mirrorLeft/Middle/Right` | `0x9fc44`... | no | — | `mirrorSamplerDefault` (render target) |

  - In both games, `misc`, `race_kit_red`, `cage`, `weatherstrip` and `frame` have
    `FresnelScalar` and `SpecularAmount` in the pixel shader. Of the other 16 body
    sampler trim techniques, 13 have only `SpecularAmount` of these two and `mottled`,
    `cloth`, `cloth2` have neither. The car's constants can turn these terms down to
    zero. None of these 21 shaders has `CubeScale` or `ChromeDiffuseScale`. The six
    exterior chrome techniques have both, including `badge_chrome` (FH1
    `0xdd300`, FM4 `0x206a4`). `CubeScale` alone does not imply chrome
    (FH1 `numplate` has it too).
  - `forza_materials.texel_scale` follows the shader: `PaintScale` for `TEXEL_PAINT_SCALE`
    (`misc`, `plastic*`, `embossed_plastic*`, `matte*`; a car's `PristinePaintScale` on them, e.g.
    the Volt's `plastic2` 0.6, is not read), none for `TEXEL_UNSCALED` (`dullplastic`, `mottled`,
    `cloth*`), `PristinePaintScale` for the rest (e.g. Veyron `frame` 0.3), `PaintScale` on the
    other texel-scaling ones (`TRIM_PAINT_SCALE`, rims). Before #508 `misc`, `plastic2` and
    `matte_colors` took `PristinePaintScale` (1.0) as paint shaders by their Normal.xml
    parameters; car files tune them as texel scales (the Veyron SS's `matte_colors` 0.1, the
    Cougar Eliminator's `misc` 0.2, the Veyron's `misc` 0.15). Applied in linear light
    (`fm.scale_texels`, `fm.scaled_family` `<technique>@<scale>`); the base fetch's gamma (the
    shaders square the cube map but not `tf0`, and write `sqrt`) is set by the runtime fetch
    constant. The later PWL decode is in `forza-decal-re.md` section 3.
  - `black` VS 0x15734 supplies hemispherical lighting. PS 0x8adf4 multiplies it by
    c157 `BlackColor`, lerps to fog and takes the square root. `black_glass` PS 0x956e8
    squares the cube sample (tf1 or tf2), computes Phong with c156/c157/c159 and
    blends towards the reflection by the saturated Fresnel weight scaled by
    `reflectionScaler * FresnelScalar`. Neither shader fetches tf0. Their diffuse
    colour and gloss now use the native trim path below.
  - In 0x85a3c the tf0 swizzle puts alpha in r3.y. The default path multiplies RGB
    by r3.y, then c169 `PristinePaintScale`, then adds the paint term times
    `1 - r3.y`. The premultiplied and stock race branches can skip those operations.
    In contrast, 0x86914 fetches only xyz and multiplies by c159 `PaintScale`.
    `Normal.xml` alone cannot decide which operation applies.

## Native exterior trims

Confirmed-static on FH1 and FM4, with DSF runtime checks below. This supersedes
the trim artwork and gloss heuristics above for the listed race techniques.
Run `uv run python tools/re/forza_lens.py extract` on the user's discs and
`uv run python tools/re/forza_trim.py` to replay the vertex and pixel programs.
The offsets below are in each game's `media/shaders/cars/shaders_v16.fxobj`.

### Carbon fibre

* FH1 `carbon_fiber`, `carbon_fiber2`, `carbon_fiber3` VS offsets 0x22030,
  0x22c18, 0x23800 and PS 0x991c8, 0x99d58, 0x9a8e8. FM4 shares VS
  0xb7a0 and PS 0x22a3c across the three. Each gets its own parameters.
  Both VSs decompress UV0 by `mad r4.xy, r2.xy, c124.yw, c124.xz` and
  multiply the result by CarbonFiberScale (FH1 c159, FM4 c130).
* The carbin's signed shorts at vertex +16 are a quaternion. With identity
  part rotation, (1,2,3,4) normalized gives oT1, oT5, oT6 equal to
  (2,-5,14), (11,10,2), (-10,10,5) divided by 15. Restoring carbin Y/Z
  order gives the normal N, tangent T and B = cross(T,N). Apply the body
  placement rotation to both N and T. Store T's angle in the polar/azimuthal
  basis of N in the fourth half of semantic 12 (+30). The vertex shader
  reconstructs T before interpolation from the same crushed angles as N
  (base plus raw damage times angle deltas) and applies the panel rotation.
  Only the wear input receives g_hDecalDamageScale after that transform.
  Damage still writes the three crush coordinates, normal deltas and UV1.
  Reconstructing B from the interpolated T and N saves an interpolator
  and can differ on curved triangles from interpolating all three axes.
* Shared.zip textures.xml binds tf1 CarbonFiberDiffuseSampler to the 64 x 64
  BC3 carbonFiber.xds and tf2 CarbonFiberSampler to the 128 x 128 DXN
  carbonFiberNormal.xds with bias enabled. The first map has 2,048 texels
  on each side of half alpha. Its RGB is unused. Copy the two BC4 normal
  planes into linear BC3 alpha and green, preserving the X blocks exactly
  at mip zero. Y takes the green channel's quantization. Both fetches use
  CarbonFiberMipBias. No cockpit light or baked weave enters the maps.
* FH1 PS clauses 14-19 and FM4 20-25 select B when tf1.a < 0.5, otherwise
  T. Let E point to the eye, (x,y) be the signed tf2 sample and A,C the
  two linear CarbonFiberDiffuseColor values. The directional diffuse
  colour is `lerp(A,C,saturate(0.5+0.5*dot(E,strand)))`. Ambient uses A.
  The directional diffuse and Phong normal is
  `normalize(N*sqrt(saturate(1-x*x-y*y))-T*x+B*y)`. Specular uses
  CarbonFiberSpecularColor2 and CarbonFiberSpecularPower2. Reflection uses
  the original normal, Schlick F0 = ((index-1)/(index+1))^2, fifth power
  and FresnelScalar. The environment, shadow and damage terms come from DSF.
* Normal.xml supplies scale 1.5, bias -0.2, greys 0.05 and 0.10,
  specular grey 0.25 at power 12 and index/scalar 1.950001/0.15.
  The Sesto Elemento supplies scale 1.25, grey 0.19 on both strands of
  the first material and zero on both of the second, specular grey 0.45
  at power 5. Vector parameters are converted from sRGB by FH1 0x82c44740
  and FM4 0x8285cfd0, scalar parameters pass through unchanged
  (`forza-lenses-re.md`, ShaderSettings loader).
* Numeric check with N=X, T=Y, B=Z, E=(0.8,0.6,0), A=0.1 and C=0.5
  linear, unit light along X and no ambient, specular, fog or reflection.
  Squaring oC0 gives 0.30/0.42 for the two threads at (0,0), and
  0.25980762/0.36373067 at (0.3,-0.4). The replay also tests the alpha
  boundary, off-axis lights and a nonzero highlight. All 216 cases pass.
* `carbon_fiber_aniso` has another program (PS 0x9b478 / 0x236d4),
  an additional CarbonFiberAnisoUVScale and reads tf2.zw. The two-plane
  map alone does not establish the missing channels. No stock race LOD
  uses it. It stays on its previous route pending a verified binding.

### Ordinary surfaces and grilles

The sampler and alpha table under **Forza's trim shaders** above gives the
program offsets. For `misc`, `plastic{,2}` and `matte{,_colors,_colors2}`
use nodamage RGB times PaintScale, ignoring alpha. For `frame` keep RGBA
and use the default pristine path RGB * alpha * PristinePaintScale. The
premultiplied/stock race boolean overrides are still unresolved. Apply
the PWL conversion in `forza-decal-re.md` section 3 before storing sRGB colour.
The `black` path uses only ambient and BlackColor, `black_glass` only
specular and reflection, `bottom` BottomColor and `rubber_trim` DiffuseColor.
The bumper frame and undercarriage have their own shared 512 x 512 BC1 maps.
The reflective programs are misc, frame, bottom, black_glass, undercarriage
and carbon. The others have no environment term. The per-channel linear
SpecularColor, amount and exponent stay separate from albedo. Breakable
glass, plates, mirrors, lamp optics, cockpit and chrome retain their routes.

FH1 grille VS 0x5720c, 0x578a0, 0x57f34, 0x585c8 and FM4 0xe888 multiply the decompressed
UV by the **signed** GrilleScale (c157 / c128). Recentring by a whole
number of periods preserves the phase and derivatives in half UVs. The
replay checks -0.68 on all four grille techniques in both games. Shared.zip
binds grille1_alpha.xds and grille2_alpha.xds even for plain grille1/2.
PS 0xd7ae0, 0xd803c, 0xd8598, 0xd8af4 / 0x391a0, 0x39888, 0x39f58, 0x3a640
multiply RGB by linear GrilleColor. Only the alpha variants need coverage.
Of 2,536 LOD1 alpha triangles, only two on RUF_Yellowbird_87 have an
exact reversed-position counterpart. This cannot establish the source
cull state. The engine bucket 0x29 blends fractional alpha with depth
writes off. DSF uses the #797 binary clip at 0.5 in colour and depth,
retaining vehicle culling. Fractional coverage and two-sided state remain
open under #795. The Carrera GT uses 0.69, Venom GT -0.68. The larger
counts in the combined audit include other meshes such as cockpit glass.
If a grille map or its defaults are missing, the converter and audit keep
the #797 cutout path. Its legacy classifier maps grilles to nodamage,
so even a grille can get a geometry cut when its UVs resolve as textured
within that atlas. A tiling or swatch classification leaves it intact.

### Engine pictures and storage

For the body the texture is determined by the race technique. The
`engine` technique itself already uses #797. The engine pictures in #315
use `frame` on the body mesh of the Ford and both Lamborghinis.
The Zonda R has separate `misc` charts on winga and exhausta. Give these native nodamage techniques their
own source UVs even in the bay under a removable cover. Shared maps
and trim visible from below are handled separately as described below.
Other hidden surfaces retain the existing DSF projection. Pack each technique's
rectangles as block-aligned translations with real border texels, storing
RGB-only maps as BC1 and frame as BC3. Include the translation in the
vertex key. When the nearest LOD fits a smaller map, reuse that map for
lower LODs that fit in its footprint. Exclude subsections that wrap or
contain a triangle larger than the packed area. Repack the remaining
candidates per level and accept only if the resulting area fits. Use a
second map for the rest. A single LOD3 left vent triangle on the
Murcielago spans 397 x 513 texels, and a Zonda R LOD4 front bumper spans
more than three V tiles. Neither should shrink the nearer artwork.
Only a failed serialized size check removes mips. Spend global tiles and
duplicate coarse charts first, then use the existing largest-first rule.
Restore levels that fit in the remaining space. Carbon and grille maps
keep their original top level. The vehicle spool limits are unchanged.

Each entry installs trim MACOs only for the body LODs it can draw.
Kind 0 includes all damage masks and the shadow LOD. Kind 2 uses the
selected exterior LOD, including retries with a different chase cabin.
Resolve aliases by material key after packing and keep the original
ordinal in the UID. All colour and depth passes belong to the same MACO.
Textures remain shared from kind 0. `rebuild_drsp` writes the MDID from
the resulting resource list after emitting every panel's submodels.

#### Measured engine detail (#315)

Run `uv run python tools/re/engine_charts.py out/engbefore out/engship`
on the same four-car builds. The largest rear body/frame UV chart is
selected by total UV triangle area, welded by exact position and UV.
The Zonda R body/frame spans less than one texel of area and has no
picture. Its rear winga and exhausta misc subsections are separate
measurements. All listed source triangles matched. Area is the fraction
of the chart surface with nonzero destination UV area and a car texture.
Shared trim swatches contribute zero. Effective texels/m are the square
root of the summed UV triangle areas in actual serialized texels divided
by the **whole** matched area in square metres. Mapped-only density
divides by the mapped area. Source uses the same triangles before porting.
The #299 atlas rectangles in the original issue covered different areas.

| Chart | LOD | Mapped triangles before/after | Area % before/after | Effective before/after | Mapped only before/after | Source |
|---|---|---|---|---|---|---|
| Ford GT frame | 1, 3 | 6/18 to 18/18 | 66.75 / 100 | 65.5 / 121.7 | 80.1 / 121.7 | 121.7 |
| Murcielago frame | 1 | 112/604 to 576/604 | 17.73 / 97.87 | 19.7 / 95.3 | 46.9 / 96.4 | 95.3 |
| Murcielago frame | 3 | 34/58 to 58/58 | 19.36 / 100 | 18.5 / 102.5 | 42.1 / 102.5 | 102.5 |
| Gallardo frame | 1 | 0/56 to 56/56 | 0 / 100 | 0 / 150.4 | none / 150.4 | 150.4 |
| Gallardo frame | 3 | 0/40 to 40/40 | 0 / 100 | 0 / 151.1 | none / 151.1 | 151.1 |
| Zonda R wing | 1 | 72/252 both | 62.56 both | 97.1 / 155.0 | 122.7 / 195.9 | 155.0 |
| Zonda R wing | 3 | 40/168 both | 62.36 both | 96.7 / 154.7 | 122.5 / 196.0 | 154.8 |
| Zonda R exhaust | 1 | 165/276 to 184/276 | 82.29 / 90.95 | 70.9 / 134.6 | 78.1 / 141.1 | 134.5 |
| Zonda R exhaust | 3 | 42/96 to 52/96 | 83.43 / 96.17 | 67.8 / 135.7 | 74.3 / 138.4 | 135.7 |

Exterior is kind 2, LOD1. Full is kind 0, mask 4, LOD3 on these cars.
The native frame centroid samples are opaque in the source and output
on both levels. Half-float UVs account for the small density differences.
The 15 Murcielago frame vent triangles and 247 Zonda R LOD4 bumper misc
triangles still use reduced maps. No density threshold is involved.

#### Other consumers of the old classes

The plate search calls detailed trim a grille and treats flat grey and
gloss trims as mounting faces. Removing those tags moved the Gallardo
rear plate 76 mm in an intermediate build (#527). Classify the native
trims only on a planner copy at LOD1. At other levels the plate depth
uses positions alone. The planner and survey match the old LOD1 classes
on 22,375 Mazda 2, 23,457 Challenger SRT8 and 23,240 Gallardo triangles.
The cockpit also imports the outer shell from the main carbin. Restore
the old classes only for its selected shell levels before building its
atlas. The local cockpit, lamp, plate and LOD reports match 742db851
on all 13 test cars. The Venom GT's chase view separately falls back to
the chase ring because the complete exterior reads 0x29b000 (#578).

#### Shared texture coordinates across damage zones

Confirmed-static on FH1 and FM4. The undercarriage programs at
`0x831e8` and `0x18340` read `UndercarriageSampler` (see the table above).
Shared.zip binds it to `undercarriage.xds`. The section name alone does
not identify the material. On the FH1 BMW M1, LOD 1 uses it for 1,423
triangles in `undercarriagea` and another 40 in `bumperFa`.

The exposure pass previously split the first chart at the boundaries of
the boot, engine bay and bumpers. Those submeshes received a sentinel
for a planar projection onto the DSF chassis sheet. `decals.plan` then
rejected them because the projection had claimed UV0. The M1 lost 123
triangles to the bay, 55 to the boot, six to the front bumper and 15 to
the rear. This explains the abrupt changes of artwork across adjacent
triangles in an unlit view from below.

Preserve UV0 on a subsection when its race shader has a dedicated shared
texture and the native route accepts its vertex data. This includes the
bumper frame, grilles and carbon maps listed above. Check the same LOD,
media, finite UV and tangent requirements as the material planner.
These triangles still occlude other faces and receive the normal damage
binding, crush positions and UV1. Missing maps, unsupported vertex data
and untextured conversions keep the projection fallback.

The remaining bright bands beside the M1 wheels came from `body/black`.
The visibility pass checked the top view but skipped downward-facing
projection tags in its ray pass. For native solid and body trims with a
`-y` projection, cast the existing seven probe rays down the vertical
axis. This tests the opposite view to the existing top view. A miss
shows that the surface is visible from underneath the intact car and
must retain its source material. Covered faces keep the existing
projection. The probes and ray tolerance are unchanged. The test does
not establish visibility from every oblique direction.

The Web Builder's unlit bottom view of the five cache-only conversions
gave the following LOD 1 triangle counts on the shared undercarriage
material. The vertex count of each scene and the total bytes of native
textures in each converter report stayed unchanged.

| Car | Before | After |
| --- | ---: | ---: |
| FH1 BMW M1 | 1,264 | 1,463 |
| FM4 Lotus Esprit Turbo | 2,054 | 2,837 |
| FH1 Ferrari F40 | 497 | 716 |
| FM4 VW Beetle | 1,161 | 1,241 |
| FH1 Peugeot 205 T16 | 1,799 | 3,082 |

The paired stock-body survey ran `split_exposed` with and without the
new guards on the same source sections. Use `load_car`, `car_dims`,
`axle_fits` and the host-free template placement from the M1 report
(hub Y -0.3984 m and axle midpoint Z 0.1148 m, rounded to four places),
with the car's own front radius, ride height and midpoint. Use the
gamedb engine placement and `trims.settings` for each car. Count native
triangles without an exposure sentinel, before packing. Deduplicate the
Miura on FH1 and FM4 by media name. This measures material routing on
721 cars, independent of spool retries and final LOD selection.

At LOD 1, 716 cars regained 221,797 triangles on native materials.
The undercarriage map alone went from 1,192,214 to 1,395,761 triangles
on the roster, with 709 cars changing. Across LODs 1, 3, 4 and 5, 718
cars regained 266,567 triangles. No native material lost triangles.
The unchanged cars were `FOR_FocusZX4_05`, `GMC_YukonXL_01` and
`KEN_T440_12`. `TOY_RAV4Sport_04` and `TOY_CorollaDX_95` also stayed
unchanged at LOD 1.

### Specular units

Confirmed-static shader equations (`tools/re/gpch.py dis 133 155 159 161 104 124`,
`forza-lenses-re.md` §7, `paint-re.md`); `#796` remains partially open for absolute
intensity scaling.

**DSF specular and alpha equations (disassembled SSIC `GPCH` pixel shaders):**

| Program | Material | Specular term (times `s_LightSpecularColour * directionallightamount`) | `tex.a` / `tex.g` role |
| --- | --- | --- | --- |
| `GPCH 133` (`7c33df1a`, PS `4EA39621`) / `GPCH 159` (+PSSM) | `<car>_Chassis` / `_LOD1` | `pow(max(R·V, 1e-4), g_hSpecularPower) * (tex.a * g_hSpecularIntensity)` (`0.03`, power `24`; no reflection) | DXT5 `tex.a` is linear (only RGB is sRGB-decoded by `D3DSAMP_SRGBTEXTURE = 1`) and directly masks `g_hSpecularIntensity` |
| `GPCH 161` (`d3f06377`, PS `B3695D8B`) / `GPCH 155` (`ef85326d`, +PSSM) | `<car>_Lights` / `_LOD1` (cloned by `GlossMaterial`) | `pow(max(R·V, 1e-4), g_hSpecularPower) * g_hSpecularIntensity` (unmasked by `tex.a`) | `tex.a` is the lamp glow mask (zero when `s9.byte2 == 0`); sRGB-decoded linear `tex.g` masks reflection (`g_hReflectionAmount`) |
| `GPCH 104` / `GPCH 124` | `GLOBAL_Tyre_LOD1` / `GLOBAL_Wheel_Blur_LOD1` | `pow(max(R·V, 1e-4), g_hSpecularPower) * tex.g` (no `g_hSpecularIntensity` uniform) | sRGB-decoded linear `tex.g` masks both specular and reflection |

DSF ClearDay lighting (`paint-re.md`, measured constants): `s_LightDirectionalColour`
`c5 = (3.0, 2.923, 2.554)` (Rec. 709 luma `D_sun = 2.91273`) and
`s_LightSpecularColour` `c6 = (40.0, 39.125, 30.194)` (Rec. 709 luma
`D_spec = 38.66621`), giving **`D_sun / D_spec = 0.07533`** (per-channel ratios
`0.0750, 0.0747, 0.0846`). These are two separate DSF lights with different
directions and do not determine Forza's absolute directional luminance or exposure.

**Forza `SpecularColor` sRGB linearisation (`#796` PR 1, confirmed-static):**
FH1 `frame` PS `0x8afd8` clauses 16–18 and `plastic2` PS `0xb4b30` clauses 7–9 use
`c42.w * SpecularAmount * linear(SpecularColor)` for the highlight, while `carbon` PS
`0x991c8` clauses 17–18 uses `c42.rgb * linear(CarbonFiberSpecularColor2)`. Forza's
CPU float4 upload routine (`FH1 0x82c44740 -> 0x8244d220`,
`FM4 0x8285cfd0 -> 0x82346b90`; `forza-lenses-re.md` §7) applies the exact piecewise
IEC sRGB-to-linear transfer per RGB channel (unclamped above `1.0`) before upload.
`trims.surface()` already linearised `SpecularColor` per channel via
`fm.srgb_to_linear`; `forza_materials.gloss_params()` now applies the same per-channel
transfer (and Rec. 709 linear luminance `(0.2126, 0.7152, 0.0722)` for chromatic
colours such as `Normal.xml`'s `rotor (1.0, 0.95, 0.8)` and `fm4/MAZ_55_787B_91`'s
gold `rim_V2 (0.85, 0.71, 0.35)`). White `(1, 1, 1)` and empty-parameter defaults
(including FH4 `wheel_emblem` / `decals.spec("wheel_emblem", {})`) are unchanged
(`linear(1.0) = 1.0`).

Across all 722 cached FH1/FM4 carbins (LOD 0/1 main + wheel sections and 138
`wheel_shadersettings.xml` files): `gloss_params` specular changes on **722/722 cars**
(`2,059` `(car, technique)` pairs; new/old ratio `min 0.0774`, `p10 0.2441`,
`median 0.3322`, `p90 0.4281`, `max 1.6914` for unclamped HDR `SpecularColor = 1.5`),
dominated by matte/dark body trims (`rubber_trim` 690 cars `0.428x`, `matte_colors`
675 cars `0.244x`, `plastic2` 666 cars `0.332x`; 703/722 cars change quantized
intensity on cockpit exterior trims). On wheels, **15 cars** carry non-white
`wheel_shadersettings.xml` `SpecularColor` overrides (`11` change quantized DSF
`g_hSpecularIntensity`, ratios `0.3322` on `fm4/MAS_300S_57` and `0.3792` on
`fm4/POR_911GT2_95` up to `0.7619` on `fm4/MAZ_55_787B_91` and `1.6914` capped at
`GLOSS_INTENSITY_MAX = 0.0625` on `fm4/HOL_HSVGTS_11`), while bright silver/white
(`1, 1, 1`) and `chrome_rim` wheels are unaffected.

**Remaining `#796` blockers:**
- `GLOSS_SPECULAR_SCALE` (`0.01` in `dsf_materials.py`, `trims.py`, `decals.py`) and
  `CHASSIS_ALPHA_LUM = 45, CHASSIS_ALPHA_GAIN = 0.55` (`TODO(fit, #796)` in
  `dsf_materials.py`, driving `GPCH 133/159` `0.03 * tex.a`) remain retained pending
  an Xbox 360 runtime frame log capturing `c42` (`shDirectionalColourAndLum`), light
  direction, and tone-map exposure in a matched Forza race scene.
- FH4 PC PBR rim/trim specular (`fh4-paint.md`) remains blocked on a PC RenderDoc
  capture logging `CB2[3][107]` (`GGXRemapping`) and `CB2[3][1145].w`.

### Coverage and checks

`decal_audit survey` on 723 cached records, FH1 first, yielded 721 unique
stock cars. Before plates and damage, 5,448,564 LOD1 triangles on 721 cars
enter the native planner, formerly 2,112,310 on legacy atlas routes and
3,336,254 on shared trim. Each car's planned counts equal its stock counts.
Carbon fibre covers 260,121 triangles on 178 cars plus 972 second-material
triangles on three of those cars. There are 180 distinct carbon cars at
any race LOD, none with material 3. Alpha grilles cover 28 distinct cars
at LOD1 and 30 at any race LOD. This is a planning survey, not a full
roster build. The converter caches the user-supplied Normal.xml and six texture inputs
per disc family independently of the car extraction stamp. Packages with
the two new colour programs (0xF024A050 and 0xF024A051) require
`archive.trim_shaders_v1`. Clipped grilles also require the existing depth
program. The twelve earlier effects keep their UIDs and bytes.

Confirmed-runtime in the deck probe on the Ford GT (two headless runs
with the same camera and palette, `vm1-20261219-215857` and
`vm1-20261219-220217`). The vertical runners resolve through the rear
glass. In the 1600 x 922 captures, x=[735,865), y=[390,484), average
each column's 8-bit luma to reduce the effect of the horizontal wires.
The mean absolute difference between adjacent columns rises from 0.80
to 1.01. This is an observation in a single scene. The Murcielago and
Gallardo covers obscure their engines in that view. These runs precede
the final coarse-LOD sharing, shell and plate changes. The Zonda R's
earlier softened stripe used a reduced nodamage map. The final build
retains its original mip.

`port_batch build --gui --packages` on the four engine cars plus Veyron
SS, Sesto Elemento, Venom GT, Carrera GT, Cougar Eliminator, Z4 GT3,
Crossfire, Country Squire and Gremlin increases per-car chunks by
196-584 KiB (median 416 KiB). In the 26 exterior/full entries all 247
new trim MACOs have submodel references. Both entries' MDID lists match
the local resources. Ford GT and Carrera GT each lose one nodamage
mip relative to #797. This can soften stripes and badges. No additional
nodamage mip is lost on the other eleven. Further work on atlas storage
and independent chart packing is tracked under #315.

#### Atlas packing, triangle-level coarse splits, and mip recovery (#315)

Confirmed-static across all 721 cached unique stock cars (FH1 first, 0 errors)
and confirmed-runtime in paired headless VM runs (`vm1-20261221-153803` before
vs `vm1-20261221-154141` after, stock 2.5 MiB archives, `-ProbeIds '1,2,3,4'
-Views 'front,left'`).

After #805 raised the default vehicle read buffer to 4 MiB (v4 CHNK), default
`--vehicle-buffer` builds already keep `mips_skipped = None` and 1:1 Forza
engine-bay chart density on all five `#315` target cars (`FOR_GT_05`,
`POR_CarreraGT_03`, `LAM_Murcielago_05`, `PAG_ZondaR_10`, `LAM_Gallardo_05`),
and zero engine/trim pictures remain in `dsf_materials.Texturing` across the
721-car roster. Five geometry- and container-derived defects still wasted
392.04 MB of kind-0 texture bytes across the roster and caused `nodamage` mip
loss and dropped calipers under the stock 2.5 MiB (`0x280000`) read limit:

1. **Exact triangle bilinear support in `decals.paint_mask`:** The summed-area
   AABB check admitted `42,819` pure-paint `body` triangles whose AABB touched
   opaque artwork even though the triangle itself never did (e.g., 268 of 375
   `body` triangles on `POR_CarreraGT_03`, quadrupling `nodamage` from 174 KiB
   to 696 KiB). After the AABB broad phase and an O(1) vertex/centroid
   bilinear check, exact 2D separating-axis intersection against each opaque
   texel's D3D9 bilinear support `[i - 0.5, i + 1.5] x [j - 0.5, j + 1.5]`
   excludes only triangles guaranteed to sample alpha `0` everywhere.
2. **Wrapped-box UV packing and axis splitting in `decals._layout`:**
   Previously any UV outside `[0, 1]` caused `_layout` to fall back to the full
   uncropped source atlas (e.g., `u = -0.0001` on `LAM_Murcielago_05` calipers
   kept `caliper_lod0` at 5.57 MiB instead of 348 KiB, forcing calipers to drop
   in stock mode). Under `D3DTADDRESS_WRAP`, shifting each triangle with span
   `< 1.0` by its box midpoint's integer tile `floor(0.5 * (lo + hi))` is exact;
   `_pack_slices` already copies wrapped texels (`% w, % h`) and BC3 alpha
   blocks (`% (w // 4), % (h // 4)`). When a merged region exceeds a candidate
   power-of-two dimension even though total area and every individual triangle
   fit (e.g., `PON_GTOJudge_69`), `_split_to_fit` splits that region along the
   overflowing axis at the median triangle box centre. Any route whose
   per-triangle translation offsets vary records `route.regions` for the vertex
   key (including `Binding.sub_uv_fn`).
3. **Triangle-level `.coarse` splitting (`decals._share_detail`, `Route.coarse`,
   `Binding.sub_tri_materials`):** Instead of sending an entire far-LOD
   subsection onto a `.coarse` map because of a few wrapping or oversized
   triangles, `_split_route_triangles` and `_absorb_candidates` route only the
   outlier triangles (and any remaining triangles outside the near packed
   rectangles) to `.coarse` via `Binding.sub_tri_materials`, keeping normal
   triangles on the crisp near map without slicing carbin geometry (e.g.,
   `PAG_ZondaR_10` `bumperFa/misc` drops from 247 to 29 `.coarse` triangles).
4. **Serialized CHNK overhead gating (`decals._worth_splitting`):** Measured
   from built VEHC kind-0 chunks, a full `FORZA_Decal_*` trim `MACO` costs
   `_TRIM_MACO_BYTES = 9952` bytes and its `TEXC` header wrapper around `DXTC`
   costs `_TEXC_OVERHEAD_BYTES = 80` bytes (`vehicle_spool.SECTOR = 0x1000`).
   A `.coarse` split is emitted only when the combined layout cannot pack, the
   split saves kind-0 bytes immediately, or shedding `.coarse` mips can free at
   least one 4 KiB read sector after paying the container overhead.
5. **Priority-ordered mip restoration (`decals._restore_mips`):** Matching the
   shedding order in `decals.fit`, spare space after the serialized size check
   restores primary near artwork (`nodamage`, `trim_*`) before secondary
   `.coarse` and `trims.SHARED.values()` (`bumper_frame.xds`,
   `undercarriage.xds`) textures.

**721-car paired roster survey (0 errors; 0 `nodamage` or `caliper` regressions, 573 cars smaller overall):**

| Metric | Before | After | Delta |
| --- | ---: | ---: | ---: |
| `nodamage` bytes (449 smaller, 0 bigger) | 482.58 MB | 206.21 MB | -276.37 MB |
| `nodamage` selected `body` triangles | 387,961 | 345,142 | -42,819 |
| `trims.RGB` `.coarse` maps | 474 | 312 | -162 |
| `trims.RGB` `.coarse` triangles (`534` tri-split subs) | 154,651 | 13,538 | -91.2% |
| `trims.RGB` uncropped near maps | 56 | 7 | -49 |
| `trims.RGB` texture + MACO bytes | 189.05 MB | 143.13 MB | -45.92 MB |
| `calipers` bytes (53 smaller, 0 bigger) | 292.89 MB | 223.15 MB | -69.74 MB |
| **Total kind-0 decal/trim/caliper bytes** | **964.52 MB** | **572.48 MB** | **-392.04 MB (-40.6%)** |

**Six-car paired verification (`FOR_GT_05`, `POR_CarreraGT_03`,
`LAM_Murcielago_05`, `PAG_ZondaR_10`, `LAM_Gallardo_05`, `NIS_370Z_10`):**

- **Default (`--vehicle-buffer`, 32 MiB / 2K):** All 6 cars keep `mips_skipped
  = None` and 1:1 Forza engine chart density (`engine_charts.py`: Ford GT 121.7,
  Murciélago 95.3/102.5, Gallardo 150.4/151.1, Zonda R wing 155.0 & exhaust
  134.6). Kind-0 VEHC shrinks on all 6: `FOR_GT_05` `-24 KiB`, `POR_CarreraGT_03`
  `-528 KiB` (`nodamage` 696->174 KiB), `LAM_Murcielago_05` `-5,292 KiB`
  (`caliper_lod0` 5,571->348 KiB, `nodamage` 348->174 KiB), `PAG_ZondaR_10`
  `-4 KiB` (`coarse_tris` 641->37), `LAM_Gallardo_05` `-200 KiB`, `NIS_370Z_10`
  `-176 KiB`. `render_compare diff` (`out/rc/atlas-315`) has 0 new flags,
  identical scores on all 6 (`FOR_GT_05` and `LAM_Murcielago_05` render
  pixel-identical; other 4 show `dE 0.1-0.9` on 2-4% of badge pixels from
  repacked UV rounding, with `POR_CarreraGT_03` badge structure `0.921 -> 0.935`).
- **Stock (`--mdxn-limit 0x2C0000`, 2.5 MiB / 512):** `POR_CarreraGT_03`
  recovers its lost `nodamage` mip (`mips_skipped: {'nodamage': 1} -> None`,
  front badge structure `0.844 -> 0.935`, `dE 7.5/8.7`); `LAM_Murcielago_05`
  regains all 4 brake calipers (`brake_calipers: [] -> ['LF','LR','RF','RR']`,
  `bumper_frame.xds` mip `1 -> 0`); `NIS_370Z_10` recovers `undercarriage.xds`
  (`mips_skipped: None`); `LAM_Gallardo_05` recovers `bumper_frame.xds`;
  `FOR_GT_05` recovers `trim_misc.coarse` and improves front badge/stripe
  structure `0.750 -> 0.776` (`nodamage` still skips 2 mips in stock 2.5 MiB
  mode because 11 LOD-1 `body/matte_colors` artist seam-jump triangles spanning
  790x882 texels keep `trim_matte_colors` at 1024x1024; default 32 MiB mode
  skips 0 mips). `render_compare diff` (`out/rc/atlas-315-stock`) reports 0 new
  flags.

## Flat black grilles

Confirmed-static and confirmed-runtime (#58, #91). Textured dark trims such as grille slats and
headlamp doors (e.g. `MRC_CougarEliminator_70` `hooda/misc` bars 60–120, `headlightLdown/misc`
bars 40–90) previously lost all bar detail on `GLOBAL_Chassis_Simple`.

In #508 the DXT test above (`is_varying`) selects pictures for atlas sampling at
Forza's texel scale (the Cougar's `misc` `PaintScale` 0.2): `dsf_trim_art`, or `dsf_trim_detail`
when their mean colour is the shared trim's. The #91 thresholds (`DETAIL_WINDOW` 5,
`DETAIL_MIN_LEVEL` 40, `DETAIL_MIN_SPREAD` 20, `GREY_MIN_LEVEL` 48, `ART_MIN_LEVEL` 128) are gone.

Earlier roster survey (#91, 573 cars, LODs 1/3/5, 512²): 553 cars changed; 201,065 LOD-1
triangles moved off shared trim (median 195/car: 129,267 detail on 544 cars, 71,766 grey on 397, 32
scaled artwork). Confirmed in game on Cougar Eliminator (visible centre grille slats; hidden
headlamp doors fixed separately in #88/#123, flat gloss/grey preservation across rebuilt sections
fixed in #173/#177).

## Gloss: Forza's specular and reflection on trims and rims

Confirmed-static and confirmed-runtime (#87, #108, #143, #176, #1020).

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
- **Specular intensity:** `GLOSS_SPECULAR_SCALE (0.01) * SpecularAmount * linear(SpecularColor)`
  (per-channel IEC sRGB-to-linear transfer matching `FH1 0x82c44740` / `FM4 0x8285cfd0`, Rec. 709
  luminance; `#796`), capped at `GLOSS_INTENSITY_MAX (0.0625)`, dropped below `GLOSS_MIN (0.005)`.
- **Specular power:** `SpecularPower * GLOSS_POWER_RATIO (1)` clamped to `4..150` (#176 fixed the
  initial `/4` Blinn assumption and added `SpecularColor` RGB mean).
- **Reflection:** Schlick Fresnel (power 5, bias `F0(FresnelIndex)`; chrome: power 16, bias 1),
  amount `GLOSS_REFLECTION_SCALE (0.5) * CubeScale * FresnelScalar / _srgb_decode(max(green, floor) / 255)`,
  capped at 16 (`green` = equivalent sRGB of the mean drawn linear texel green, floor
  `GLOSS_GREEN_FLOOR = 16` on atlas regions and `GLOSS_CELL_GREEN_FLOOR = 2` on colour cells).
  Confirmed-static (#1020): GPCH 155 (`Lights_LOD1`) and GPCH 130 (`Lights`) sample
  `g_samDiffuseMap` with `D3DSAMP_SRGBTEXTURE = 1` (`Driver.exe 0xbc017e -> 0xbc3b2c`,
  `dwCaps = 0x409008 & 0x8000` on 150/150 vanilla host chassis textures), so the pixel shader
  multiplies `g_hReflectionAmount` by linear `_srgb_decode(tex.g)`. Dividing by raw sRGB
  `green / 255` previously left dark rims and `chrome_rim` with only 0.15%–10% of their intended
  reflection (`research/wheels.md`, "Rim brightness"). `car_render._channel` likewise decodes
  `"r"`, `"g"`, `"b"` from sRGB to linear (keeping `"a"` linear) to match D3D9 hardware fetches
  on `Lights_LOD1`, `GLOBAL_Tyre`, `GLOBAL_Chassis_Simple`, and `GLOBAL_Wheel_Blur_SpokeDisc`.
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

**Since #508 no trim goes to the shared chrome:** no trim technique that samples `baseSampler` has a
chrome shader ("Trim artwork"), so `trim_art` draws those parts as Forza's trim shader does
(texel x `PaintScale`, gloss material); `forza2dsf.CHROME_GREYS` / `chrome_uv` still read
`dsf_trim_metal#<grey>` names but nothing writes them. The earlier rule, for the record:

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

## Stock vs upgrade part selection (#575)

**Confirmed-static (`FM4 default.xex`, `FH1 default.xex`, `Media/cars/Shared.zip/CarPartAttributes.xml`, `gamedb.slt`).**
Forza does not guess stock parts from section name suffixes; both games run the exact same two-stage visibility pipeline on every car's `.carbin` (main and cockpit):

1. **`GetPartsList` (`FM4 0x828a8a80..0x828a99c8`, `FH1 0x82bf6988..0x82bf78a8`):**
   - Pushes **72 fixed base section names** (`body`, `bumperFrameF/R`, `mirrorL/R`, `trunk`, `trunk1`, `grille`, `wheelLF/LR/RF/RR`, `interior`, `seatL/R`, `steering_wheel`, `headlightL/R`, `headlightLdown/Rdown`, `taillightL/R`, **44** `glass*`/`lexan*` names, `exhaust`, `exhaustL`, `exhaustR`, `exhausta`, `exhaustLa`, `exhaustRa`) into `include`.
   - Loops over the 43 upgrade slots (`FM4 0x82d8a160`, `FH1 0x832a1cb8`, stride 16, `hasParts` flag at byte `+0x0d`). **14** tables carry a `PartsStringID` column: **7 visual tables** with non-zero rows (`List_UpgradeRearWing`, keyed by `Ordinal = Data_Car.Id`, plus six `CarBodyID`-keyed tables `List_UpgradeCarBodyFrontBumper`, `List_UpgradeCarBodyRearBumper`, `List_UpgradeCarBodyHood`, `List_UpgradeCarBodySideSkirt`, `List_UpgradeCarBodyWeight`, `List_UpgradeCarBodyChassisStiffness`, joined via `List_UpgradeCarBody WHERE IsStock = 1`) and **7 engine tables** (`List_UpgradeEngineCSC`, `DSC`, `Exhaust`, `FuelSystem`, `Ignition`, `Intake`, `Intercooler`) whose `PartsStringID` is always `0`.
   - For each installed (stock: `IsStock = 1`) row with non-zero `PartsStringID`, queries `SELECT PartsString FROM List_PartsStrings WHERE Id=%d` (`FM4 0x82149178`, `FH1 0x821416ac`), splits on `,` (`0x2c`), and routes `"-<name>"` tokens (`0x2d`, e.g. `-seatL`/`-seatR`) to `exclude` and all others to `include`.
2. **`SetActiveParts` (`FM4 0x82906630..0x82906d08`, `FH1 0x82daf2c8..0x82daf9a0`, 438 insns in both):**
   - If the caller passes an empty `include` vector (`FM4 0x82906670..0x829066b0`, `FH1 0x82daf308..0x82daf348`), substitutes the **89 `<DefaultParts>` patterns** loaded from `Media/cars/Shared.zip/CarPartAttributes.xml` (`FM4 0x82906d08`, identical in FM4 and FH1; includes `#`-suffixed defaults such as `mirrorR#` and `wingcenter#`).
   - Clears `part->visible = 0` (`part+0x108` in FM4, `part+0x118` in FH1) on every section.
   - Enables every pattern in `include` via case-insensitive `*`/`?` globbing (`FM4 0x82937338`, `case_sensitive = 0`; `FM4 0x828ef730`, `FH1 0x82d94c68`), replacing `#` with `"A"` else `""`, and also enables `matched + "_*"` (`FM4 0x8215132c`; e.g. `hooda_vent`, `headlightL_Cover`).
   - Disables every pattern in `exclude` (`FM4 0x828ef7b8`, `FH1 0x82d94cf0`).
   - Enables `<gauge>_min*` for all 15 gauges (`FM4 0x828f89f4..0x828f8d7c`, `0x829068a4`; `FH1 0x82daf544`); DSF's `cockpit.fit` also keeps `_mid*` and `_max*` to calibrate dial sweeps.
   - Enables the **13 `<NonUpgradeableParts>` globs** from `CarPartAttributes.xml` (`FM4 0x82906d08` / `0x82905a48`, identical in FM4 and FH1): `doorLF*`, `doorRF*`, `door*`, `engine*`, `badge*`, `undercarriage*`, `a_pillar*`, `boot*`, `roof1*`, `roof2*`, `roof3*`, `hoodR*`, `hoodL*`.
   - Rear-bumper-matched exhausts (`FM4 0x82906974..0x82906cf8`, `FH1 0x82daf610..0x82daf990`): finds the active `bumperR*` section, extracts `suffix = name[7:]`, disables all `exhaust*`, and if `len(suffix) == 1` tries `exhaustL<suffix>` / `exhaustLa` / `exhaustL` and `exhaustR<suffix>` / `exhaustRa` / `exhaustR`, falling back to `exhaust<suffix>` / `exhausta` / `exhaust` only when neither L nor R matched.

**Converter rule (`forza2dsf.vanilla_sections`, `forza2dsf.stock_part_tokens`):**
`load_car` (via `port_car.prepare_car`, `forza2dsf.cli`, or `cached_gamedb`) and `cockpit.fit` pass `(name, gamedb)` into `vanilla_sections`, running `GetPartsList` + `SetActiveParts` (keeping `_min`/`_mid`/`_max` gauge poses for cockpit calibration, and selecting `wheel` / `wheela` separately in `load_car`). Because static XEX analysis alone did not confirm Forza's runtime rendering on five non-standard stock-part cases, the converter also applies four data-derived preservation rules with no per-car exceptions:

- Unions the **32 non-upgrade `<DefaultParts>` patterns** from `CarPartAttributes.xml` (omitting the 6 `gamedb`-governed upgrade slots, raised pop-ups, and `exhaust*`), preserving `mirrorRa` (`AUS_MiniCooperS_65`, `AUS_ShowCaseMiniCooperS_65`) and `wingcentera` (`PAN_050_Abruzzi_11`) without admitting any upgrade variant.
- Skips Turn 10 empty-slot placeholder stubs (sections whose LOD 1 subsections all use the dummy material `<section>_LOD1`, e.g. the 8-tri placeholder meshes in sections `exhaustLa`/`exhaustRa` with materials `exhaustLa_LOD1`/`exhaustRa_LOD1`) during exhaust matching, so placeholder meshes do not suppress real `exhausta` on `TOY_Camry_07` and `LAM_ReventonRoadster_09` and are dropped on 9 other FH1 cars.
- If zero standard `exhaust[LR]?<suffix|a|>` sections exist, preserves non-placeholder, non-upgrade `exhaust*` sections (`CHE_4_CorvetteC6R_06`'s `exhaustaL`/`exhaustaR`).
- Preserves non-upgrade glazing not listed among the 44 fixed `glass*`/`lexan*` names (`glassM` on `HEN_VenomGT_12`/`LAM_DiabloSV_97`, `glassLHLdown`/`glassRHLdown` on `LOT_EspritTurbo_80`/`MIT_Starion_88`), while still dropping raised pop-ups (`*up`), aftermarket lamp lenses (`glassLHLb`/`glassLTLd`/`glassLTLm`), and duplicate `damageglassLTL`.

Across all **722** cached main carbins and **718** cockpit carbins (`703` non-stub, `15` stub; `0` missing from `gamedb.slt`):

- **55 distinct main carbins change** (`667` unchanged) vs the old suffix heuristic:
  - **34 distinct cars** drop leaked aftermarket/Forza-aero upgrades (36 category memberships; `fm4/BMW_850CSi_96` and `fm4/SAT_SkyRedline_07` appear in two categories): `cageRace` on 5 FM4 roadsters, `wingRace`/`bumperFRace` on 3 cars, standalone aftermarket `wing[c-g]` on 10 cars, stacked `skirtL/R[c-g]` on 6 cars, digit-suffixed `bumperF0` on `POR_997GT3_07`, aftermarket exhausts on 7 cars, aftermarket taillights/mirrors/glass on 4 cars.
  - **4 distinct FH1 cars** gain/switch to their `IsStock = 1` stock parts: `VW_IECorrado_95` (`bumperRd`, `skirtLb`/`skirtRb`) and 3 ShowCase cars (`FIA_ShowCase500AbarthSS_10`, `PEU_ShowCase205T16_84`, `AUS_ShowCaseMiniCooperS_65` applying stock `cagerace` and `-seatR`/`-seatL`).
  - **7 distinct cars** drop unreferenced duplicate/junk sections (`steering_wheel001` x5, including `FIA_ShowCase500AbarthSS_10`; 0-tri `driver` x1; duplicate `damageglassLTL` x1).
  - **11 distinct FH1 cars** drop Turn 10 eight-triangle placeholder `exhaustLa`/`exhaustRa` meshes (`BUS_TOUR_12`, `CHE_Express2500Cargo_05`, `DOD_Durango_99`, `GMC_YukonXL_01`, `KEN_T440_12`, `LAM_ReventonRoadster_09`, `NIS_Leaf_11`, `TOY_Camry_07`, `TOY_CorollaDX_95`, `TOY_RAV4Sport_04`, `VOL_XC70_12`), preserving real exhausts where present (`BUS_TOUR_12` and `NIS_Leaf_11` have no real exhaust section).
- **7 non-stub cockpit carbins change** (`696` unchanged): 4 FM4 roadsters (`BMW_507_59`, `JAG_XK120_54`, `MG_MGA_58`, `TRI_TR3_62`) drop leaked `cageRace`; 3 FH1 ShowCase cars apply stock `cagerace` / `-seatL` / `-seatR`. Downstream cockpit filters (`cockpit.geometry.SKIP_SECTIONS`/`SHELL_SKIP`, `cockpit.chase.LOD1_CABIN`) now preserve stock `cagerace` (`1,084` and `932` LOD 0 tris on the two ShowCase rally cars) while upgrade cages are dropped upstream by `vanilla_sections`.

## Wheel blur techniques on body models (#431)

**Confirmed-static (`FH1 default.xex`, `FM4 default.xex`, `shaders_v16.fxobj`,
`Shared.zip/ShaderSettings/Normal.xml`) and confirmed-runtime (`vm2-20261221-070628` before vs
`vm2-20261221-070846` after).**

1. **On wheel models (`CTireModel`, `GetModelType() == 1`: `FH1 0x82611b80`, `FM4 0x82b891f0`),**
   `blur_lip` / `blur_lip_V2` (`FH1 ps 0xeef60`, `FM4 ps 0x47e74`) samples `baseSampler` (`wheel.xds`),
   multiplies diffuse by `PaintScale * TintColor`, adds Phong specular and Fresnel cubemap reflection,
   and writes `oC0.w = c40{blurRimGeomTexBlend}.x * c57{alphaDirtAmount}.x` (`0` below 175 rpm, fading
   in at speed; `forza-lamps-blur-re.md` §2.6). `forza_materials.classify_wheel` and
   `forza2dsf.wheel_role` therefore keep every `blur*` technique skipped on wheel sections.
2. **On car body models (`CCarBodyModel`, `GetModelType() == 3`: `FH1 0x8309fb30`, `FM4 0x82859198`),**
   `BindMaterial` (`FH1 0x82da0c58` at `0x82da0dd0..0x82da0f68`, `FM4 0x828fa3b0` at
   `0x828fa4f0..0x828fa67c`) checks `IsTireTechnique(tech)` (`FH1 0x82d91ee0`, `FM4 0x828eccd8`)
   and `IsWheelTechnique(tech)` (`FH1 0x82d92020`, `FM4 0x828ece18`, prefix-matching `blur_lip`,
   `blur_rim`, `chrome_blur_lip`, `chrome_blur_rim` and their `_V2` variants appended by
   `FH1 0x82da0a70..0x82da0ad8`). Because `GetModelType() != 1`, `BindMaterial` rejects the wheel
   technique and unconditionally substitutes `CCarBodyModel::GetMissingTechnique()` = `"missing"`
   (`FH1 0x82db4568`, `FM4 0x8290ad30`).
3. **Forza's `missing` pixel shader (`FH1 ps 0xf5490`, `FM4 ps 0x1c9cc`)** has identical microcode to
   `black` (`FH1 ps 0x8adf4`, and in FM4 literally shares shader `0x1c9cc`):
   `rgb_linear = SH_ambient * BlackColor.rgb`, fog lerp, `sqrt`, and `oC0.w = alphaDirtAmount.x`
   (`1.0`, opaque), with no `baseSampler` fetch, no `blurRimGeomTexBlend`, and no specular or
   reflection. `Normal.xml`'s `<missing>` does not override `BlackColor`, leaving the compiled CTAB
   default `(0.001, 0.001, 0.001, 1)` linear (opaque flat dark black).

**Converter rule (`forza_materials.BODY_WHEEL_BLUR_TECHNIQUES`, `forza_materials.classify`,
`forza2dsf.materials.material_for`, `cockpit.geometry._procedural_flat_colour`):**
On body models, `missing` and the eight wheel-blur techniques (`blur_lip`, `blur_rim`,
`chrome_blur_lip`, `chrome_blur_rim`, and their `_V2` variants) classify as `(TRIM, None)` (DSF
`GLOBAL_Chassis_Simple(_LOD1)` stride-28 skinned flat dark trim; no atlas texture family). Actual
wheel sections still use `classify_wheel` / `wheel_role` and skip all `blur*` techniques.
`cockpit.promote_lod` no longer rewrites `steering_wheel` `blur*` to `"black"`; its promoted
flat-colour path derives `(3, 3, 3, 255)` from `missing`'s linear `BlackColor = 0.001`.

**Full cached roster survey (723 cars: FH1 + FM4 + DLC, all sections and LODs):**
- Non-wheel `blur*` subsections: **3 subsections across 1 car** — `fh1/FOR_TaurusSHO_10`, stock
  section `steering_wheel`, LODs 1–3 (202 tris each), technique `blur_lip` (the only stock
  `steering_wheel` with a previously skipped technique, and the only stock car with any
  `IsWheelTechnique`/`IsTireTechnique` subsection on a non-wheel section; non-stock upgrade
  `wingrace` on `fm4/AST_DB9_05` has 4 `chrome_rim` + 1 `outer_rim` subsections, dropped by
  `vanilla_sections`). Cockpit carbins: 0 `blur*` subsections; `missing*` authored directly: 0.
- **Verification:** 5-car `render_compare diff` (`out/rc/taurus-wheel-431`: `FOR_TaurusSHO_10` plus
  4 wheel-blur controls `FOR_F350SuperDuty_08`, `NIS_370Z_10`, `FOR_FocusRS500_10`, `AST_DB9_05`)
  reports 1 changed (`FOR_TaurusSHO_10` `1.479 -> 1.479`, 0 exterior flags) and 4 byte-identical
  controls. Paired VM runs (`vm2-20261221-070628` vs `vm2-20261221-070846`, `-ProbeIds 1 -Views
  left,right,front -DriveKey Left -DriveSeconds 4 -Palette 0`) confirm the dark steering wheel
  draws in chase and exterior side views, aligns with the driver's hands, and steers cleanly with
  no errors or cockpit regression.

## Open

1. **Coverage:** #797 supplies exterior badge shaders. Blended grille coverage and culling
   remain open (#795).
2. **Damage textures:** `damage.xds` / `damagelights.xds` and DSF's damage decal path.
3. **Custom effects:** Check per-car custom shaders against the shared effect tables above.
4. **Trim artwork open items (#508).** The legacy classifier still serves missing
   media and unverified techniques. Visibility tests are shared with exposed geometry.
   See **Native exterior trims** for the race techniques that bypass these tests.
5. **Gloss limits:** On atlas regions DSF masks reflection by texel green (grille bars reflect more
   than gaps, unlike Forza); `GLOSS_SPECULAR_SCALE`, `GLOSS_REFLECTION_SCALE`, and
   `CHASSIS_ALPHA_LUM`/`CHASSIS_ALPHA_GAIN` (`TODO(fit, #796)`) await Xbox `c42`/exposure
   measurements ("Specular units").
