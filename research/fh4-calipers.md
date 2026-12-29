# FH4 stock caliper reflectance (#1240, confirmed-static)

For attachment, eligibility, material overrides and atlas packing see
[FH4 non-spinning brake calipers](wheels.md#fh4-non-spinning-brake-calipers).
The values below are linear RGB at normal incidence for the clean car.
They describe material inputs before scene lighting, exposure, weather,
damage or dynamic livery. Encode once to sRGB for the DSF caliper atlas.

## Reproducing the shader reads

In Steam FH4 `media/_library/Shaders.zip`, open each shader's directory.
Read `<shader>.shaderbin` CBMP and TXMP as in [the lens notes](fh4-lenses.md).
Offsets below locate the count at the start of each table. Disassemble
`<shader>CarLightScenario.pc.pso` with `tools/re/gpch.py`'s `disassemble`.
Line numbers count from the first line of the D3DDisassemble output,
including the signature. Cn means CB0[0][n], Tn the **binding slot**
(the number in brackets, not the disassembler's resource index).

| Shader | CBMP | TXMP | PS lines |
| --- | --- | --- | --- |
| `int_simplediffuse` | 0x674 | 0x6e4 | 107, 1027–1028, 1038–1039 |
| `m_ch1norm_ch2gloss_sch1lerp` | 0x764 | 0x9d0 | 139–149 |
| `clc_ch2norm_ch1knockoutmask` | 0x764 | 0x920 | 667–677, 697–729, 1671, 1700–1711 |
| `clc_metalch2normalch1mask` | 0x734 | 0xaa8 | 148–211, 752–757, 800–829, 1818, 1847–1858, 1873 |
| `m_ch1normglossalphaemissive` | 0x764 | 0xa94 | 152–153, 186–198, 819–845 |

### Interior simple diffuse

CBMP bytes 0, 16 and 32 are 1472405926, 2475239088 and 237580586.
PS 107 multiplies C1 by C2 into r3. The same product starts Schlick
and its complement multiplies C0. Thus `F0 = C1*C2` and
`R = C0*(1-F0) + F0`. All 50 stock draws have C2.rgb = (1,1,1).
They must stay identical. A unit test with C2.rgb = (0.5,0,1) distinguishes
both uses of the product from the former C1-only calculation.

### Unconditional metal blend

C8.xy consists of two separate scalars, 2675727233 and 3810360922
at bytes 128 and 132. Multiply TEXCOORD1 (v0.zw) by these after undoing
the importer's V flip. Both texture reads use S1[1] wrap at that UV.
C12.x (1870714593) selects T28 (1284940182) in place of C1 (237580586).
T17.r (2837404023) always supplies the weight. The two MADs give
`R = F0 = C0 + T17.r * (colour * C2 - C0)`, with C0 = 2434032491,
C2 = 530277512 and zero diffuse. Neither single-channel lerp switch
participates. Filter mapped tint in linear space, including DXGI 29
(RGBA8 UNORM sRGB), at the common texel centres.

All 20 stock draws use C1. Both Hummers use scale (1,1) and the
256×256 BC4 `glossvariation_001_mask` (10–251). Both RX-7s use
(0.75,0.25) and the 64×64 BC4 `roughness_coarse_003_glos` (36–245).
With C0.r = 0.1, C1.r = 1 and C2.r = 0.449585 or 0.549585, the
predicted red ranges are 95–178 and 112–193 before BC3 compression.
Use the texture on the mesh. A single swatch loses the variation.

### CLC materials

For `clc_ch2norm_ch1knockoutmask`, the clean branch sets r4.z and
r6.rgb to zero, making r2.x = 1. C10.x (1812199748) and runtime
CB3[4][43].y together enable normal-map T22.a as a factor on C0.
The Tipo 61 disables C10.x. C10.y (145932671) is also off. Its T17.r
knockout would affect normal and gloss. At normal incidence Schlick
returns C0 (2475239088) and C1 (1472405926) multiplies the specular
result. With r2.x = 1 there is no diffuse contribution. Applying
`R = C0*C1` to (0.971519,0.959915,0.915324) and white predicts
(252,250,245) on all four corners at both LODs, observed before packing.

For `clc_metalch2normalch1mask`, C16.x and C16.z (94634471 and
1312426078) are off throughout the caliper roster. This selects
C0 (1940513503) and C1 (2221386404) over T18 and T19. Without a
livery or damage, r7.x = 0 and r3.w = 1, so r5.z = C11.x (2263846833,
0.65 or 1 on these cars). The clean branch sets r10.w to zero,
leaving r5.y = r5.z. C2 (2475239088) supplies the Fresnel input.
PS 819–826 can further multiply it by T25.a when C16.w (1812199748)
and runtime CB3[4][43].y are both on. C16.w is set on the two 599XXs
and the ID.R. Keep this runtime normal-map modulation out of the
base reflectance. The final two MADs mix the diffuse and tinted
specular terms directly, giving `R = lerp(C0, C1*C2, C11.x)`.
The Ferrari inputs 0.0168074, 0.456411, 0.1 and 0.65 predict sRGB 53.
The former generic diffuse route gave 95.

## Stock audit and paired builds

Run `fh4 stock --host-free --all` with the FH4 database. For each of
759 player scenes, call `fh4_calipers.read` with stock placeholders,
manufacturer colours and database. Record shader, pass, selected LODs,
merged fields and swatch or tile at `_resolve_mesh_material`, plus the
packed atlas digest. This counts selected source draws per LOD before
subsection merging or LOD fallback. Across 31 shaders, 7,961 exterior
and 5,373 full draws were considered. 664 cars emitted calipers.

| Shader | Cars | Exterior | Full | Changed draws |
| --- | ---: | ---: | ---: | ---: |
| `int_simplediffuse` | 10 | 40 | 10 | 0 |
| `m_ch1norm_ch2gloss_sch1lerp` | 4 | 12 | 8 | 20 |
| `clc_ch2norm_ch1knockoutmask` | 1 | 4 | 4 | 8 |
| `clc_metalch2normalch1mask` | 7 | 24 | 18 | 42 |
| `m_ch1normglossalphaemissive` | 101 | 338 | 183 | 0 |

The last shader has C15.z (200487307) off for all 521 draws, so its
white C3 (3272132913) never contributes emission. The caliper decoder
already ignores that colour. Of 495 cutouts, 56 on 15 cars have C14.z set
(conditional CH1 gloss lerp). This separate cutout path remains open
under #1240. The other 26 draws are opaque.

Compared with `ed908298`, 70 draws and 12 packed atlases changed.

| Media | Draws per car | Old → new swatch or tile |
| --- | ---: | --- |
| HUM_H1Alpha_06, HUM_H1AlphaOpenTop_06 | 8 | (179,180,180) → CH2 tile |
| MAZ_RX7_97, MAZ_RX7SpiritR_02 | 2 | (196,197,196) → CH2 tile |
| MAS_Tipo61_60 | 8 | (255,255,255) → (252,250,245) |
| BMW_M5_95, MAS_GranTurismoS_10 | 4 | (245,246,246) → (173,174,174) |
| MAS_Ghibli_14 | 2 | (245,246,246) → (173,174,174) |
| for_focusrs_03 | 8 | (245,246,246) → (173,174,174) |
| FER_599XX_10, FER_599XXEvolution_12 | 8 | (95,95,95) → (53,53,53) |
| VW_94_IDR_18 | 8 | (195,187,179) → (136,131,125) and (207,175,127) → (145,122,87) |

Paired host-free packages for all 12 plus FOR_Phoenix_16,
FOR_MustangRTRSpec5_18, ACU_IntegraR_01 and BMW_2002Turbo_73 passed
`dsfcar.validate` on both sides. The last four match byte for byte
in each chunk and all six ZIP members. Only ZIP timestamps differ.
The Hummer chunks grow 167,936 bytes each. MAZ_RX7_97 grows 4,096
bytes and all other chunk sizes stay fixed.

For `render_compare diff`, assign merge IDs 304–319 in sorted media
order. Use the before DSF scene as the common reference because the
default loader expects Xbox carbins. Mark the stationary caliper
materials as `other` (reported as `added`). At 800×450 only that
region crosses the threshold, on the Focus, ID.R, both 599XXs and M5.
Isolating the packed caliper materials in a matched 400×400 physical
day render shows changed pixels on all 12. These are offline checks.
