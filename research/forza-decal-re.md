# Forza decals, badges, emblems and paint-through shaders

Sections 1 through 5 are the Stage 1 investigation and proposed design (#794).
**Section 6 records the implementation, corrected bindings and tests.**
The pseudocode and proposed retirements in section 5 are historical.

---

## 1. `Driver.exe` 1.04 Live Vehicle Paint Constant Upload (`confirmed-static`)

The central architectural question for live garage-colour paint-through decals
(`lerp(palettePaint, tex.rgb, tex.a)`) is whether `Driver.exe` uploads vehicle
paint/palette uniforms only to vanilla `GLOBAL_Chassis` materials, or to **any**
custom `GPCH` material on the vehicle that declares them.

**Result (`confirmed-static`): `Driver.exe` uploads every active `SPSS`/`SPSP`
paint uniform unconditionally into a single per-vehicle `ShaderParamSet` and
binds by CRC32 parameter name hash to ANY `GPCH` effect on the vehicle that
declares those uniforms. There is zero material-UID, shader-name, or flag
gating.**

### 1.1 Per-Vehicle Palette Override Assembly (`0x00899140`–`0x0089941F`)

Called on vehicle setup and garage colour changes (`0x008087DE`, `0x008758D6`,
`0x00879109`, `0x008CF970`; garage preview `0x00594B44` calls `0x008CF910`):

- Reads the active `SPSS`/`SPSP` palette set (set stride `0xDC4`, record stride
  `0xDC`, entries are 24-byte `{u32 crc32, u32 type, float4 value}`) into a
  `0x13C`-byte per-vehicle override array (`count` at `+0x138`), copying **all**
  stored palette parameters verbatim (`0x00899224`–`0x0089925B`).
- Synthesizes two derived uniforms automatically:
  - `g_OneMinusFresnelbias` (CRC32 `0xCF4083FF`, global slot `[0x00F40154]`,
    type 1 scalar) = `1.0 - g_fresnelbias` (`0x00899343`–`0x00899388`, loading
    `1.0f` from `0x00DD6414` and matching `g_fresnelbias` `0x00D73B98` via
    `[0x00F40150]` at `0x00899264`).
  - `g_vec3TintColour3MinusTintColour2` (CRC32 `0x0AF8E7CA`, global slot
    `[0x00F4014C]`, type 3 float3) = `g_vec3TintColour3 - g_vec3TintColour2`
    (`0x00899394`–`0x00899412`, matching `0x0C66FD71` at `[0x00F40148]` and
    `0x7B61CDE7` at `[0x00F40144]`).

### 1.2 Uniform Push to Vehicle `ShaderParamSet` (`0x00899420`–`0x008994E9`)

- Allocates one `ShaderParamSet` per submitted vehicle via `0x00BA96B0(0x1E)`
  (capacity 30 entries) and pushes **every** entry from the `0x13C`-byte palette
  array (scalars via `0x00BA9760`, vectors directly at `[edi+8]`/`[edi+0xC]`)
  into the **exact same `ShaderParamSet`** that carries `g_PanelTransforms`
  (`[0x00F400F4]` = `0x7493F1F9`), `g_v4PerPanelData` (`[0x00F40108]` =
  `0x469BB634`), `g_v4LightColours` (`[0x00F4010C]` = `0xE3A81DC0`), and
  `g_vecDirtinessDecalControl` (`[0x00F40118]` = `0xD2C46D9F`).
- Invoked identically on every vehicle render path:
  - **Garage / Frontend**: `0x00594B33` (alloc) -> `0x00594B74` (`call 0x00899420`)
    -> `0x00594E8A`/`0x00594EA0`/`0x00594EB6` (panel/damage/lights) ->
    `0x00594F18`–`0x00594F24` (submit model with that `ShaderParamSet`).
  - **Gameplay (clean exterior & full LODs)**: `0x008A8421`, `0x008A8822`,
    `0x008AA32B`, `0x008AABAD`, `0x008A46F6`, `0x008A4A07`, `0x008A58A5`,
    `0x008A60BD`. (Shift/white preview override at `0x008AA355`–`0x008AA416`
    overwrites the tint uniforms to `(1, 1, 1, 1)` inside the same
    `ShaderParamSet`, so custom shaders also honour Shift tinting automatically.)

### 1.3 Effect Parameter Discovery & Binding (`0x00BC44A0`, `0x00BC36D0`, `0x00BC2F60`)

- At `GPCH` load (`0x00BC44A0`), the engine enumerates every parameter of the
  loaded `ID3DXEffect` (`GetDesc` vtable `+0x0C`, `GetParameter(NULL, i)`
  `+0x20`, `GetParameterDesc` `+0x10`) and hashes its HLSL identifier with
  `dsf_crc32` (`0x00BAA250`).
- At draw (`0x00BC36D0` -> `0x00BC2F60`), every parameter hash present in the
  vehicle's `ShaderParamSet` is uploaded via `0x00BC3840`
  (`ID3DXEffect::SetFloat` / `SetVector`, vtable `+0x88`).

### 1.4 Exact Live Paint Uniform Names & CRC32 Hashes (`GPCH 14` / `GPCH 26` / `SPSP`)

Notice the exact spellings — several differ from informal shorthand:

| HLSL Uniform Name | CRC32 (`0x00BAA250`) | Global Slot VA | Type | Source |
|---|---|---|---|---|
| `g_vec3TintColour2` | `0x7B61CDE7` | `0x00F40144` | `float3` | `SPSP` base paint colour (also `GPCH 14/26`) |
| `g_vec3TintColour3MinusTintColour2` | `0x0AF8E7CA` | `0x00F4014C` | `float3` | Synthesized at `0x008993C4` (`Tint3 - Tint2`; used by `GPCH 14/26` for metallic flop) |
| `g_fresnelpower` | `0xA9A5C2FB` | — (copied verbatim) | `float` | `SPSP` clearcoat Fresnel exponent |
| `g_fresnelbias` | `0x00D73B98` | `0x00F40150` | `float` | `SPSP` clearcoat Fresnel F0 bias |
| `g_OneMinusFresnelbias` | `0xCF4083FF` | `0x00F40154` | `float` | Synthesized at `0x0089934B` (`1.0 - g_fresnelbias`) |
| `g_hCustomReflectionAmount` | `0x125C46C9` | — (copied verbatim) | `float` | `SPSP` reflection scalar (note exact `Custom` spelling) |
| `g_hCustomFresnelPower` | `0x5FF45556` | — (copied verbatim) | `float` | `SPSP` LOD1 Fresnel power (`GPCH 26`) |
| `g_hSecondSpecularIntensity` | `0x67AF386F` | — (copied verbatim) | `float` | `SPSP` metallic flake specular intensity |
| `g_hSecondSpecularPower` | `0xBB969B86` | — (copied verbatim) | `float` | `SPSP` metallic flake specular power |
| `g_vec4TintColour1_Alpha` | `0x8A25FA8C` | `0x00F40140` | `float4` | `SPSP` (uploaded, unused by vanilla `GPCH 14/26`) |

---

## 2. `Driver.exe` 1.04 Alpha-Test, Depth/Shadow Passes & `MODL` Cap (`confirmed-static`)

### 2.1 `MARP` Type-11 Render States vs HLSL `clip()` (`texkill`)

- `0x00DB4800`–`0x00DB4BE0` registers 30 `rs_*` parameter hashes into
  `0x01447628`–`0x0144769C`, including `rs_zwriteenable` (`0x01447628`),
  `rs_alpharef` (`0x01447648`), `rs_alphafunc` (`0x0144764C`),
  `rs_alphablendenable` (`0x01447650`), `rs_zbias` (`0x0144767C`), and
  `rs_zslopebias` (`0x01447680`).
- `0x00BC2200` flushes 34 internal render states (jump table `0x00BC27C0`) to
  `IDirect3DDevice9::SetRenderState` (vtable `+0xE4`):
  - **Alpha test (states 2 & 3, `0x00BC227B`–`0x00BC22DA`)**: if
    `rs_alphafunc == 7` (`D3DCMP_ALWAYS` default), sets
    `D3DRS_ALPHATESTENABLE(0x0F) = 0`. Otherwise sets
    `D3DRS_ALPHAFUNC(0x19) = LUT_0x00E9858C[val]` (`{1..8}`),
    `D3DRS_ALPHAREF(0x18) = val >> 8` (`0x00BC22A3: shr edx, 8`, i.e. fixed-point
    shifted by 8 bits!), and `D3DRS_ALPHATESTENABLE = 1`.
  - **Depth bias hazard (states 20 & 21, `0x00BC25B1` / `0x00BC258C`)**:
    `rs_zbias` sets `D3DRS_DEPTHBIAS(0xC3)` (`val * 5.960465e-8 * 64.0`) and
    `rs_zslopebias` sets `D3DRS_SLOPESCALEDEPTHBIAS(0xAF)`. The default-state
    restore routine `0x00BBC420` resets `rs_alphafunc = 7` (`0x00BBC50A`) and
    `rs_alpharef = 0` (`0x00BBC57E`), **but does NOT restore `rs_zbias` or
    `rs_zslopebias`!** Stage 2 materials must therefore **never** emit
    `rs_zbias` or `rs_zslopebias` in a `MARP`.
- **Vanilla DSF vehicle convention**: Across all 150 vanilla vehicles in
  `dngvehicles.sp`, **0** materials set `MARP` `rs_alphafunc`/`rs_alpharef`;
  only `rs_alphablendenable=1`, `rs_zwriteenable=0`, and `rs_cullmode=0/1`
  appear. Instead, **36 of 198** vanilla SSIC vehicle `GPCH`s (`GLOBAL_Glass`
  `46/47/49/54`, `GLOBAL_props` `78`, all `Dials` `151/153/163`) execute HLSL
  `clip()` (`texkill`) in `ps_3_0`.
- **Conclusion**: `clip(tex.a - 0.5)` in `ps_3_0` is strictly cleaner than
  `MARP` alpha-test states, avoids the `rs_alpharef >> 8` fixed-point encoding,
  works identically in opaque `zwrite=1` colour passes and custom depth/shadow
  passes, and keeps all `MARP` render states minimal.

### 2.2 Depth Pass (`0xC41D2DA4`, `GPCH 48`) & Shadow Pass (`0x55B3FEFD`, `GPCH 53`) — Critical Hazard

- Disassembling vanilla `GPCH 2`, `10`, `48`, and `53` confirms that **both**
  pass 2 (`0xC41D2DA4`, `GPCH 48`) and pass 7 (`0x55B3FEFD`, `GPCH 53`) run
  `PC\DepthPass.hlsl` (`Encode_R8G8B8A8` with `dsx`/`dsy`
  `BiasValue::fAdaptiveBiasedValue` into an `A8R8G8B8` PSSM shadow-map render
  target):
  - Pass 2 (`0xC41D2DA4`, `GPCH 48`): **damaged/crushed** shadow-map depth pass
    (applies `g_v4PerPanelData` + crush sampler `s12`).
  - Pass 7 (`0x55B3FEFD`, `GPCH 53`): **undamaged** shadow-map depth pass.
  - **Neither shader samples `g_samDiffuseMap`.**
- Furthermore, `MODL` `extra[i]` bit 5 (`0x20`, `0x006C2639`–`0x006C2656`) only
  skips `0x55B3FEFD` (`[0x00F3FFF0]`), **not** `0xC41D2DA4` (`[0x00F3FFF4]`).
- **Hazard**: If an unchopped floating badge/emblem quad skips `cutout.py` and
  keeps vanilla `GPCH 48`/`53` on passes 2 & 7, passes 2 & 7 rasterize the
  entire opaque rectangular quad into the PSSM shadow map, casting a dark
  rectangular shadow box onto the car body immediately behind the floating
  badge!
- **Solution**: Ship two tiny custom depth-pass `GPCH`s (`FORZA_DecalDepth_Dam`
  for pass 2 `0xC41D2DA4` and `FORZA_DecalDepth_Undam` for pass 7 `0x55B3FEFD`,
  stride-32 `GPVD_STANDARD`) that sample `g_samDiffuseMap` at `TEXCOORD0`,
  execute `clip(tex.a - 0.5)`, and emit the exact `Encode_R8G8B8A8` depth
  output. Every transparent texel is discarded from both PSSM passes, while
  opaque strokes cast pixel-accurate shadows.

### 2.3 `MODL` Transparent Submodel Cap (`T < 16`, `0x006C2625`–`0x006C2666`)

- In `MODL`, `extra[i]` bit 1 (`0x02`; `0x5` = opaque, `0x7 = 0x5 | 0x2` =
  transparent) routes submodels into the transparent draw list.
- At `0x006C2663` (`and eax, 0xF`), the per-part/per-LOD transparent submodel
  count `T` is masked modulo 16 (`MAX_TRANSPARENT_SUBS = 15`). Reaching
  `T >= 16` silently drops submodels.
- As measured across all 721 built cars in §4.4, v4 native lamp optics already
  push `T` up to `11` (`ALF_Spider_86`, `TOY_CelicaST205_94`). Making decals
  transparent per-part-and-technique would overflow `T >= 16` on **45 cars**
  (peaking at `T = 22` on `PAN_050_Abruzzi_11`).
- Keeping alpha-tested decals **opaque (`extra = 0x5`, `rs_alphablendenable = 0`,
  `rs_zwriteenable = 1`, PS `clip(tex.a - 0.5)`)** paired with
  `FORZA_DecalDepth_Dam`/`Undam` on passes 2 & 7 consumes **0 transparent
  submodel slots** (0 overflows across all 721 cars) while matching Forza's own
  `ZWRITEENABLE = 1` on bucket `0x28` badges/emblems (§3.2).

---

## 3. Forza `shaders_v16.fxobj`, `Normal.xml` & `default.xex` Decode (`confirmed-static`)

### 3.1 Xenos PWL Gamma Texture Fetch (`sign_xyz = 3`, `sign_w = 0`)

Inspecting the Xbox 360 Xenos GPU texture fetch constant at `+0x1C` dword 0
across FH1 and FM4 `.xds` archives confirms that **all five car atlases** carry
low byte `0xFE` (`sign_x = sign_y = sign_z = 3` = hardware `PWLGammaToLinear`,
`sign_w = 0` = linear unsigned alpha):

| Atlas | `+0x1C` dword 0 | RGB decode | Alpha decode |
|---|---|---|---|
| `nodamage.xds` | `0x880000FE` | `PWLGammaToLinear` | Linear |
| `nodamage_LOD0.xds` | `0x900000FE` | `PWLGammaToLinear` | Linear |
| `Lights.xds` | `0x840000FE` | `PWLGammaToLinear` | Linear |
| `wheel.xds` | `0x820000FE` | `PWLGammaToLinear` | Linear |
| `interior_LOD0.xds` | `0x840000FE` | `PWLGammaToLinear` | Linear |

Notice that DSF's PC D3D9 pipeline does **not** set `D3DSAMP_SRGBTEXTURE` on
vehicle samplers; `FORZA_Decal` therefore decodes `tex.rgb` with the exact
Xenos PWL curve in HLSL (or pre-linearizes into `A8R8G8B8`/DXT5 with matching
precision, see §5.4), while keeping `tex.a` untouched linear `[0, 1]`.

### 3.2 `default.xex` Alpha-Test, Draw Buckets & Shadow Substitution

Disassembling `FH1` and `FM4` `default.xex` (`out/re3b/*/image.bin`) confirms
how Forza classifies and draws badge/emblem/grille/stitching geometry:

- **Alpha-tested material classification**:
  - `FH1 0x82D94080` / `FM4 0x828EEBC8` (material flag `+0x83` in FH1, `+0x73`
    in FM4): returns `1` iff `stristr(techName, ...)` matches `"badge"`,
    `"grille"`, `"emblem"`, or `"stitching"`.
  - `FH1 0x82D93F68` (flag `+0x86`): returns `1` iff `stristr` matches
    `"grille"` or `"stitching"` AND NOT exact `"grille1"` / `"grille2"`.
- **Draw-bucket render states (`FH1 0x82D9D960`, `0x82DAA960` jump table `0x8223EBE8`, `0x82DA8E60`, `0x82DA13A8`)**:
  - Xbox 360 D3DRS setters verified against `RB_DEPTHCONTROL` (`0x2934(r3)`) and
    `RB_COLORCONTROL` (`0x293C(r3)`):
    - `0x82456290` = `D3DRS_ZENABLE (0x28)` (default `1`)
    - `0x824551C0` = `D3DRS_ZWRITEENABLE (0x30)` (`rlwimi r11, r4, 2, 0x1d, 0x1d`, default `1`)
    - `0x8244CCD8` = `D3DRS_ALPHABLENDENABLE (0x3C)` (default `0`)
    - `0x824565D0` = `D3DRS_ALPHATESTENABLE (0x60)` (`rlwimi r11, r4, 3, 0x1c, 0x1c`, default `0`)
    - `0x8244CD80` = `D3DRS_HIGHPRECISIONBLENDENABLE (0x134)` (default `0`)
  - **Bucket `0x28`** (`badge`, `emblem`, `stripe_badge`, `badge2`, `0x82DAAA74`):
    sets `0x2E4 |= 0x80` (`ALPHABLENDENABLE = 1`, `SRCALPHA, INVSRCALPHA` +
    `HIGHPRECISIONBLENDENABLE = 1` at `0x82DA8E74`–`0x82DA8E80`) **AND** sets
    `0x2E7 |= 0x08` (`0x82DAAA88`), which at `0x82DA13A8`–`0x82DA13EC`
    explicitly forces **`ZWRITEENABLE = 1`**!
  - **Bucket `0x29`** (`grille1_alpha`, `grille2_alpha`, `stitching`, `0x82DAAACC`):
    sets `0x2E4 |= 0x80` (`ALPHABLENDENABLE = 1`) and leaves `0x2E7 & 0x08 == 0`,
    which at `0x82DA13DC`–`0x82DA13EC` clears `ZWRITEENABLE = 0`; immediately
    afterward (`FH1 0x82DA13F0`–`0x82DA143C`, `FM4 0x828FAB1C`–`0x828FAB68`),
    techniques matching `stristr(name, "grille") || stristr(name, "blur_rim")`
    override `ZWRITEENABLE = 1` (see §9).
  - **Shadow-map pass substitution (`FH1 0x82DA0168`–`0x82DA019C`)**: swaps
    `"badge"` -> `"shadowMap_badge"` (`FH1 ps=0xE22D0`), whose pixel shader is
    two instructions (`tfetch r0._w__, r0.xyx, tf0; mulsc0 oC0.___w, alphaDirtAmount.x, r0.y`)
    paired with hardware alpha test so transparent badge pixels do not cast
    shadows.

### 3.3 Decoded Forza Pixel Shader Equations (FH1 & FM4 — Verified Against Xenos Microcode)

Every technique below was disassembled from `shaders_v16.fxobj` and verified
against `tools/re/xenos.py` over 50 random inputs per technique on **both** FH1
and FM4. Let `T = (PWL(tex.rgb), tex.a)`, `P = PaintColor` (linear),
`L_diff = SH + sun_col * NdotL`, `E2 = env^2`, `Fr = saturate(FresnelScalar * (F0 + (1 - F0)*(1 - NdotV)^5))`
where `F0 = ((FresnelIndex - 1)/(FresnelIndex + 1))^2`, and `spec = SpecularAmount * (R.L)^SpecularPower`.
**FH1 and FM4 equations are bit-for-bit identical** on every technique except
`brake_badge` (where FM4 omits `sun_col` tint on diffuse).

#### A. Alpha-Tested / Cutout / Soft-Alpha Techniques

| Technique | FH1 / FM4 PS Offset | Sampler | Decoded Linear Albedo & Shading (`oC0.rgb = sqrt(C)`) | Output Alpha `oC0.w` | `Normal.xml` Defaults | Current Converter Bug |
|---|---|---|---|---|---|---|
| `badge` | `0xD96F8` / `0x3B47C` | `baseSampler` (`nodamage`) | `A = T.rgb * PaintScale` (**no `PaintColor` blend**); `C = lerp(A * L_diff + spec, E2, Fr)` | `T.a * alphaDirtAmount.x` | **`PaintScale = 0.5`**, `Spec = 4.0 / 128`, `FresnelIndex = 1.65`, `FresnelScalar = 1.0` | **`badge` missing from `TEXEL_PAINT_SCALE` -> drawn at `1.0x` (2x too bright!) + 31.8x `cutout.py` explosion** |
| `emblem` | `0xDB9B4` / `0x3D9A4` | `baseSampler` (`nodamage`) | `base = lerp(P * PaintScale, T.rgb, T.a)`; `A = base * PaintScale`; `C = lerp(A * L_diff + CubeScale * E2 * T.rgb, E2, Fr)` | `T.a * alphaDirtAmount.x` | **`PaintScale = 0.13`**, **`CubeScale = 0.8`**, `Spec = 0`, `FresnelIndex = 1.65`, `FresnelScalar = 1.0` | **Drawn as flat white/silver `1.0x` diffuse cutout; loses dark metallic `0.13x` diffuse, `0.8 * E^2 * T.rgb` chrome reflection, AND live `PaintColor` blend** |
| `stripe_badge` | `0xDDABC` / `0x3F4F4` | `baseSampler` (`nodamage`) | Full `body` paint shader: `A = lerp(P * PaintScale, T.rgb, T.a)`, `SH` diffuse + metallic lobes (`Spec2/3`) + clearcoat `lerp(..., E2, Fr)` | `T.a * alphaDirtAmount.x` | Not in `Normal.xml` (CTAB: `PaintScale = 1.0`, `FresnelIndex = 1.65`, `FresnelScalar = 1.0`) | **Cut out to static `Chassis` atlas; loses live garage paint colour & metallic clearcoat; 24.3x explosion** |
| `badge2` | `0xDC698` / `0x3E780` | `Badge2Sampler` (`tf4`) | `A = lerp(P * PaintScale, T.rgb, T.a)`; `C = lerp(A * L_diff + spec, E2, Fr)` | `T.a * alphaDirtAmount.x` | `PaintScale = 1.0`, `Spec = 4 / 128`, `FresnelIndex = 1.65`, `FresnelScalar = 1.0` | **Loses live garage paint colour; 56.0x `cutout.py` explosion** |
| `badge_chrome` | `0xDD300` / `0x206A4` | **NONE** | Procedural chrome: `A = ChromeDiffuseScale`, `C = lerp(A * L_diff + CubeScale * E2, E2, Fr)` | **`1.0` (OPAQUE!)** | `ChromeDiffuseScale = 0.5`, `CubeScale = 0.45` | **FALSELY in `fm.ALPHA_TESTED`! `cutout.py` chops solid chrome badges against unrelated `nodamage` alpha (`185 -> 2,284` tris across 12 cars)** |
| `cockpit_badge` | `0xDB13C` / `0x3D050` | `CockpitInteriorHiSampler` (`interior_LOD0`) | `A = T.rgb * PaintScale`; `C = A * L_diff + spec` (no env reflection) | `T.a * alphaDirtAmount.x` | `PaintScale = 0.5`, `Spec = 0.17 / 20`, `FresnelScalar = 0` | Cutout / interior atlas downscale |
| `brake_badge` | `0xE1D28` / `0x418C4` | `baseSampler` (`nodamage`) | `A = T.rgb * PaintScale`; `C = A * sun_diff + spec` (no env reflection) | `T.a * alphaDirtAmount.x` | `PaintScale = 1.0`, `Spec = 4 / 128`, `FresnelScalar = 0` | Rarely used on LOD 1 exterior (0 cars in cache) |
| `wheel_emblem`, `wheel_emblem_V2` | `0xF1560`, `0xF204C` / `0x495C8` | `baseSampler` (`wheel.xds`) | `A = lerp(T.rgb * TintColor, T.rgb, T.a)`; `C = lerp(A * L_diff + spec, E2, Fr)` | `T.a * alphaDirtAmount.x * (1 - blurRimGeomTexBlend)` | `FresnelIndex = 1.65`, `FresnelScalar = 1.0`, `TintColor = (1,1,1)`, `Spec = 4 / 128` (NB: `Tire/Normal.xml` `FresnelMin/Max` tags are unread by PS) | **Not cut out at all (114 cars); full quad rendered on wheels without alpha clip** |
| `grille1_alpha`, `grille2_alpha` | `0xD803C`, `0xD8AF4` / `0x39888`, `0x3A640` | Global `Grille1Sampler` / `Grille2Sampler` | `A = T.rgb * srgb_to_linear(GrilleColor)`; `C = A * L_diff` (no spec/env) | `T.a * alphaDirtAmount.x` | `GrilleColor = 0.8 sRGB -> 0.6038 lin` | Mapped to opaque `TRIM` (loses mesh see-through holes on 88+37 cars) |
| `defrost_lines` | `0xD6C04` / `0x38948` | `baseSampler` (`nodamage`) | `A = T.rgb * PristinePaintScale` (no `* T.a` premul); `C = A * L_diff + spec` | `T.a * alphaDirtAmount.x` | `PristinePaintScale = 1.0`, `Spec = 4 / 128`, `FresnelScalar = 0` | Mapped to opaque `TRIM` (6 cars) |

#### B. Paint-Blending Techniques (`PAINT_TECHNIQUES` + `dullplastic` / `frame`)

| Technique | Sampler | Decoded Albedo Formula | Clearcoat `lerp(..., E2, Fr)`? | Output Alpha | Current Converter Handling |
|---|---|---|---|---|---|
| `body`, `body_2`, `body_3`, `headlight_paint`, `lights_body`, `cockpit_body` | `baseSampler` (`nodamage` / `Lights`) | `A = lerp(P * PaintScale, T.rgb, T.a)` (when `StripeColor.a = 0`) | **Yes** (`FresnelIndex = 1.55`, `FresnelScalar = 0.9` — clearcoat sits **over** decals!) | `1.0` | Plain `body` goes to `GLOBAL_Chassis` (live paint, drops `nodamage` decal artwork on 183+49+1 cars or relies on `trim_art` split) |
| `weatherstrip`, `engine` | `baseSampler` (`nodamage`) | `A = T.rgb * PristinePaintScale * T.a + P * PaintScale * (1 - T.a)` | No (`FresnelScalar = 0`) | `1.0` | Mapped to `TRIM` / `trim_art` (`ART_MIN_OPAQUE = 0.5`); loses live paint where `T.a < 0.5` |
| `race_kit_red`, `cage` | `baseSampler` (`nodamage`) | `A = T.rgb * PristinePaintScale * T.a + P * PaintScale * (1 - T.a)` | **Yes** (`FresnelIndex = 1.65`, `FresnelScalar = 1.0`) | `1.0` | Mapped to `TRIM` / `trim_art`; loses live paint where `T.a < 0.5` |
| `dullplastic` | `baseSampler` (`nodamage`) | `A = lerp(P, T.rgb, T.a)` (no `PaintScale` factor) | No (`FresnelScalar = 0`) | `1.0` | Mapped to `TRIM` / `trim_art`; loses live paint where `T.a < 0.5` |
| `frame` | `baseSampler` (`nodamage`) | `A = T.rgb * PristinePaintScale * T.a` (no `PaintColor`) | No (`FresnelScalar = 0`) | `1.0` | Mapped to `TRIM` / `trim_art` |

**Key Shader Insight (`confirmed-static`)**: On Forza's `body`, `body_2`,
`body_3`, `stripe_badge`, `badge2`, and `emblem`, the decal albedo is blended
with live `PaintColor` **before** lighting and **underneath** the Fresnel
clearcoat (`lerp(lit, E^2, Fr)`). Because `Driver.exe` uploads every `SPSP`
paint uniform to any custom `GPCH` (§1), a single `FORZA_DecalPaint` shader can
reproduce this exact live-garage-colour blend + clearcoat on the GPU without
ever splitting geometry or baking a fixed factory paint colour!

---

## 4. 723-Car Offline Roster Survey (`dsff decal_audit`)

Run via `uv run dsff decal_audit survey --build <build_dir> --out out/decal-audit --jobs 4`
at Idle priority (`jobpool`) across all **723 cached Forza car folders**
(`175` FH1 + `548` FM4 = **721 unique media names**, 2 overlapping FH1/FM4,
**0 errors**, 85.0 s wall time), joined read-only against the 721 built
`work/<media>.{json,log,chnk}` artifacts.

### 4.1 Alpha-Tested / Cutout Techniques (LOD 1 Body, Wheels, Cockpit & Built All-LOD `cutout.py`)

Total LOD 1 `cutout.py` CPU time alone: **56.35 s** (well over 2.5 CPU-minutes
across all built LODs). Across all 721 built cars, `cutout.py` explodes
**83,709** Forza badge/emblem triangles into **2,243,908** synthetic triangles
(**26.8x** average explosion, with **36** marching-squares fallbacks).

| Technique | Cars | Subs | Orig Tris | Dropped (`<1%`) | Mixed Alpha | Opaque | LOD 1 `cutout.py` (`in -> out`, Ratio, FB) | Built All-LOD `cutout.py` (`in -> out`, Ratio, FB) | Soft-Alpha Texels (`1..254`) | Shader Defect |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `badge` | 722 | 4,499 | 184,657 | 17,519 | 153,405 | 13,733 | `24,398 -> 836,298` (**34.3x**, 14 FB) | `57,628 -> 1,833,496` (**31.8x**, 30 FB) | 15.9% | `PaintScale = 0.5` omitted (184,546 tris / 718 cars 2x too bright) |
| `emblem` | 648 | 1,917 | 640,370 | 31,927 | 41,860 | 566,583 | `24,636 -> 368,225` (**14.9x**, 3 FB) | `24,181 -> 365,100` (**15.1x**, 6 FB) | 3.8% | Missing `PaintScale = 0.13`, `CubeScale = 0.8 * E^2 * T.rgb`, and live paint blend |
| `bump_stitching` | 520 | 733 | 234,190 | 140,656 | 35,823 | 57,711 | — | — | 6.5% | Cockpit trim stitching (`interior_LOD0`) |
| `wheel_emblem` | 124 | 124 | 7,514 | 43 | 2,071 | 5,282 | — | — | 9.0% | **Not cut out at all** — full unclipped quads on 124 cars' wheels |
| `liveryBadge` | 119 | 683 | 71,363 | 0 | 0 | 0 | — | — | 0.0% | Historical unconditional skip. See §10 for stock artwork. |
| `z_gauge_emissive_alpha` | 101 | 142 | 16,449 | 1,233 | 14,391 | 825 | — | — | 25.5% | Cockpit dial overlay (`interior_LOD0`) |
| `grille1_alpha` | 91 | 112 | 10,951 | 4,907 | 1,736 | 4,308 | — | — | 0.8% | Mapped to opaque `TRIM` (loses mesh see-through holes) |
| `stitching` | 82 | 146 | 30,699 | 13,472 | 141 | 17,086 | — | — | 1.6% | Cockpit stitching (`interior_LOD0`) |
| `grille2_alpha` | 38 | 45 | 4,659 | 1,322 | 735 | 2,602 | — | — | 0.8% | Mapped to opaque `TRIM` (loses mesh see-through holes) |
| `stripe_badge` | 15 | 24 | 4,337 | 1,257 | 977 | 2,103 | `740 -> 19,705` (**26.6x**, 0 FB) | `1,672 -> 40,622` (**24.3x**, 0 FB) | 10.3% | Loses live garage paint + clearcoat |
| `badge_chrome` | 12 | 19 | 10,277 | 1,191 | 389 | 8,697 | `185 -> 2,284` (**12.3x**, 0 FB) | `185 -> 2,284` (**12.3x**, 0 FB) | 6.0% | **Not alpha-tested in Forza!** Falsely chopped against unrelated `nodamage` alpha |
| `defrost_lines` | 7 | 8 | 2,111 | 811 | 277 | 1,023 | — | — | 2.7% | Mapped to opaque `TRIM` |
| `badge2` | 5 | 7 | 346 | 70 | 153 | 123 | `43 -> 2,406` (**56.0x**, 0 FB) | `43 -> 2,406` (**56.0x**, 0 FB) | 0.8% | Loses live garage paint + `Badge2Sampler` |

### 4.2 Paint-Blending Techniques (`PAINT_TECHNIQUES` on Exterior & Wheels)

Across all 723 cached cars, **477 unique cars** lose live garage paint colour on
one or more non-plain-`body` paint-blending subsections, and **186 unique cars**
have mixed-alpha decal artwork (`a >= 128` + `a < 128`) directly on `body`
itself (`21,668` mixed triangles + `126,115` opaque decal triangles):

| Technique | Cars | Subs | Orig Tris | Mixed Cars | Mixed Tris (`a<128` & `a>=128`) | Opaque Decal Tris | Paint-Only Tris | `trim_art` Dropped (`<50%` opq) | Cars Losing Live Paint | Tris Losing Live Paint |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `body` | 722 | 5,031 | 5,469,546 | 186 | 21,668 | 126,115 | 5,321,763 | 5,332,119 | 0 | 0 |
| `emblem` | 639 | 1,431 | 381,491 | 453 | 36,955 | 323,462 | 21,074 | 27,883 | **469** | **58,029** |
| `body_2` | 531 | 1,079 | 496,169 | 49 | 2,314 | 31,476 | 462,379 | 463,510 | 0 | 0 |
| `weatherstrip` | 430 | 529 | 89,407 | 1 | 3 | 87,525 | 1,879 | 1,879 | **13** | **1,882** |
| `body_3` | 18 | 21 | 12,404 | 1 | 20 | 1,297 | 11,087 | 11,087 | 0 | 0 |
| `stripe_badge` | 13 | 20 | 2,715 | 10 | 749 | 1,199 | 767 | 1,210 | **12** | **1,516** |
| `race_kit_red` | 8 | 10 | 699 | 0 | 0 | 313 | 386 | 386 | **6** | **386** |
| `badge2` | 5 | 6 | 284 | 5 | 113 | 101 | 70 | 143 | **5** | **183** |
| `dullplastic` | 1 | 1 | 38 | 0 | 0 | 38 | 0 | 0 | 0 | 0 |

### 4.3 Atlas Resolution & Crowding Impact (`#315` Blurry Badges & Engine Bays)

| Metric | Roster Value (721 unique cars) | Impact |
|---|---|---|
| Native Forza `nodamage.xds` | `1024x1024`: **703** cars; `512x512`: 18 cars | 1.05M source texels |
| Native Forza `nodamage_LOD0.xds` | `2048x2048`: **717** cars; `1024x1024`: 1 car | 4.19M source texels |
| Exterior `512x512` `Chassis` atlas est. scale | median **0.443x**, p10 **0.314x**, min **0.206x** | **5.1x–23.6x pixel-area loss** on badges/engine bays (`#315`) |
| Interior `512x512` atlas `nodamage` scale (718 built logs) | median **0.227x**, p10 **0.162x**, min **0.121x** (`CHE_NovaSS_66`, `FOR_RS500_87`, `MER_300SLR_55`, `ASC_KZ1R_12`, `DOD_Challenger392_12`, `CIT_C1_11`) | **19.4x–68.3x pixel-area loss** (4.4x–8.3x linear blur!) |
| Cars tagged `atlas_blur` (`>= 3.0x` linear downscale with badges) | **693 / 721** cars (96.1%) | Eliminated by dedicated `1.0x` `FORZA_Decal` DXT5 atlas |

### 4.4 `MODL` Transparent Submodel Headroom (`T < 16`, 721 Built Cars)

Distribution of current max transparent submodels per part/LOD (`extra & 0x02`,
`flag == 7`) across all 721 built cars (`work/<media>.chnk`):

| `T` | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | `>= 16` Overflows |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Clean Exterior (`VEHC[2]`) | 17 | 51 | 13 | 120 | 75 | 325 | 52 | 50 | 12 | 4 | 2 | **0** |
| Full Entry (`VEHC[0]`) | 13 | 45 | 27 | 118 | 83 | 329 | 57 | 38 | 8 | 2 | 1 | **0** |

Comparing Stage 2 decal routing strategies against the hard `T < 16` engine limit:

| Strategy | Max `T` Across Roster | Cars Overflowing `T >= 16` | Worst Cars |
|---|---:|---:|---|
| Transparent decals (per-part × technique) | **22** | **45 cars** | `PAN_050_Abruzzi_11` (6+16=22), `AMC_Pacer_77` (10+10=20), `ALF_Spider_86` (11+8=19), `FER_458Spider_12` (6+13=19), `CHE_4_CorvetteZR1_11` (8+11=19) |
| Transparent decals (merged per-technique) | **13** | 0 (only 2 slots left) | `ALF_Spider_86` (11+2=13), `TOY_CelicaST205_94` (11+2=13), `AMC_Pacer_77` (10+2=12) |
| **Opaque (`extra = 0x5`, PS `clip`) + `FORZA_DecalDepth`** | **11** (unchanged) | **0** | Zero transparent submodels consumed; 4–14 slots preserved |

### 4.5 Roster Defect Tags & Worst Badge/Emblem/Decal Cars

Across all 721 unique cars: `badge_paintscale_0.5`: **718**, `soft_alpha_edges`:
**707**, `atlas_blur`: **693**, `emblem_metallic`: **646**, `alpha_dropped`:
**585**, `lost_live_paint`: **477**, `cutout_explosion`: **251**,
`cutout_fallback`: **8**.

Highest-severity cars combining static geometric/shader defects and visual
Forza-oracle vs current-DSF Lab ΔE (`out/decal-audit/worst-decals.jpg`):

| Rank | Car | Game | LOD 1 Cutout (`in -> out`) | Built Cutout (`in -> out`) | Lost Paint Tris | Blur | Primary Visual Failure |
|---:|---|---|---:|---:|---:|---:|---|
| 1 | `DOD_ChallengerHemi_70` | FM4 | `236 -> 4,223` | `104 -> 4,894` | 237 | 4.3x | Washed-out `D O D G E` / `Challenger R/T` emblems + lost paint |
| 2 | `CHR_Cuda426_71` | FH1 | `215 -> 2,669` | `311 -> 5,174` | 185 | 4.4x | Washed-out HEMI / Barracuda badges & chrome emblems |
| 3 | `DOD_ChallengerSRT8_09` | FM4 | `29 -> 643` | `86 -> 1,681` | 29 | 6.0x | Over-bright jagged `SRT 8` rear emblem (dE 34.7) |
| 4 | `FOR_Coupe_40` | FM4 | `281 -> 12,455` | `594 -> 18,735` | 108 | 4.2x | 44.3x LOD1 cutout explosion + emblem metallic loss |
| 5 | `AMC_Pacer_77` | FM4 | `96 -> 2,301` | `136 -> 4,268` | 28 | 4.2x | Heavy cutout + `ext_T=10` (overflows `T=20` if per-part transparent) |
| 6 | `AMC_Gremlin_73` | FM4 | `73 -> 2,519` | `149 -> 4,798` | 4 | 4.6x | **Missing rear tailgate stripe** in current DSF (dE 30.8) |
| 7 | `FOR_CountrySquire_66` | FM4 | `247 -> 9,332` | `755 -> 20,265` | 1 | 4.5x | **Missing tailgate woodgrain decal panel** + 37.8x explosion (dE 28.5) |
| 8 | `PAG_ZondaCinque_09` | FM4 | `222 -> 11,610` | `364 -> 17,810` | 35 | 4.4x | 52.3x explosion; glowing washed-out rear script (dE 47.5) |
| 9 | `CHE_BelAir_57` | FM4 | `353 -> 5,344` | `451 -> 7,821` | 216 | 4.8x | Washed-out rear gold V-chevron & Bel Air scripts (dE 43.4) |
| 10 | `FER_F151_11` | FH1 | `337 -> 13,672` | `363 -> 14,513` | 309 | 4.7x | 40.6x explosion; chalk-white vs dark-chrome Prancing Horse (dE 40.1) |
| 11 | `CHE_NovaSS_66` | FM4 | `604 -> 9,162` | `672 -> 11,484` | 1,542 | 8.3x | Worst atlas blur (0.121x) + 1,542 lost-paint tris |
| 12 | `AST_DBR1_58` | FH1 | `248 -> 22,582` | `550 -> 37,674` | 2 | 5.6x | **Worst cutout explosion on roster: 91.1x LOD1 (37,674 built tris!)** |

---

## 5. Stage 2 Implementation Blueprint — Native GPCH `FORZA_Decal` Architecture

Following the proven `FORZA_Lamp` v4 pattern (`src/dsfforza/convert/lamp_shaders.py`
and `tools/asi/src/mod_ssic.cpp`), Stage 2 replaces `cutout.py` polygon chopping
and restores live garage paint + exact Forza badge/emblem shading using **6 tiny
`fx_2_0` GPCH shaders** (stride-32 `GPVD_STANDARD`, zero `d3dx9_36.dll` runtime
dependency, embedded in SSIC and mirrored to `tools/asi/src/decal_shaders_data.h`).

### 5.1 Shader Roster & GPCI UIDs (`0xF024A040`–`0xF024A045`)

| Shader Name | GPCI UID (`<II`) | Passes Assigned | Vertex Decl | Blend / Depth State | Purpose & Forza Techniques Covered |
|---|---|---|---|---|---|
| `FORZA_DecalCutout_Full` | `0xF024A040, 100` | Colour passes (`COLOUR_PASSES`, 6 passes) | `GPVD_STANDARD` (32 B) | Opaque (`extra = 0x5`, `rs_alphablendenable = 0`, `rs_zwriteenable = 1`, PS `clip(a - 0.5)`) | Clean exterior (`FULL`, cubemap `s1` = `SHARED_CUBEMAP_UID`) for `badge`, `emblem`, `cockpit_badge`, `wheel_emblem`, `wheel_emblem_V2`, `defrost_lines`, `grille1_alpha`, `grille2_alpha` |
| `FORZA_DecalCutout_LOD1` | `0xF024A041, 100` | Colour passes (`COLOUR_PASSES`, 6 passes) | `GPVD_STANDARD` (32 B) | Opaque (`extra = 0x5`, `zwrite = 1`, PS `clip(a - 0.5)`) | Full-entry LODs 3/4/5 & interior (`LOD1`, spherical env `s1`) for the same alpha-tested cutout techniques |
| `FORZA_DecalPaint_Full` | `0xF024A042, 100` | Colour passes (`COLOUR_PASSES`, 6 passes) | `GPVD_STANDARD` (32 B) | Opaque (`extra = 0x5`, `zwrite = 1`, optional PS `clip(a - g_fAlphaClip)`) | Live-paint-blending decals (`FULL`, cubemap): `body`/`body_2`/`body_3` mixed-alpha decal patches, `stripe_badge`, `badge2`, `emblem` (with `PaintColor` blend), `weatherstrip`, `race_kit_red`, `cage`, `engine`, `dullplastic` |
| `FORZA_DecalPaint_LOD1` | `0xF024A043, 100` | Colour passes (`COLOUR_PASSES`, 6 passes) | `GPVD_STANDARD` (32 B) | Opaque (`extra = 0x5`, `zwrite = 1`, optional PS `clip(a - g_fAlphaClip)`) | Same live-paint-blending shader for LODs 3/4/5 (spherical env) |
| `FORZA_DecalDepth_Dam` | `0xF024A044, 100` | Pass 2 (`0xC41D2DA4`) | `GPVD_STANDARD` (32 B) | Opaque (`zwrite = 1`, PS `clip(a - 0.5)`) | Damaged/crushed PSSM shadow-map depth pass (`g_v4PerPanelData` + `s12` crush morph + `g_samDiffuseMap` alpha clip + `Encode_R8G8B8A8`) |
| `FORZA_DecalDepth_Undam` | `0xF024A045, 100` | Pass 7 (`0x55B3FEFD`) | `GPVD_STANDARD` (32 B) | Opaque (`zwrite = 1`, PS `clip(a - 0.5)`) | Undamaged PSSM shadow-map depth pass (`g_samDiffuseMap` alpha clip + `Encode_R8G8B8A8`) |

*(Note: `FORZA_DecalCutout_*` and `FORZA_DecalPaint_*` can alternatively be
collapsed into a single 2-variant `FORZA_Decal_Full`/`FORZA_Decal_LOD1` pair
controlled by per-material `MARP` parameters `g_v4DecalParams` and
`g_v4DecalSpec`, cutting the total GPCH count from 6 to **4**:
`FORZA_Decal_Full`, `FORZA_Decal_LOD1`, `FORZA_DecalDepth_Dam`,
`FORZA_DecalDepth_Undam`. Keeping them unified into 4 GPCHs minimizes SSIC size
and `D3DXCreateEffect` compile cost with zero runtime branching cost!)*

### 5.2 Exact HLSL Equations & Uniform Bindings (Zero Guesswork)

Using the unified 4-GPCH design (`FORZA_Decal_Full` / `FORZA_Decal_LOD1` +
`FORZA_DecalDepth_Dam` / `FORZA_DecalDepth_Undam`):

#### Per-Vehicle Engine-Uploaded Uniforms (bound automatically by `0x00BC2F60`)
- Standard transforms/lighting/damage (identical to `FORZA_LampBacking_*` and `GPCH 14/26`):
  `g_matWorldViewProj`, `g_matWorld`, `g_matWorldInvTranspose`, `g_vec3EyePos`,
  `g_v4LightDir`, `g_v4LightCol`, `g_v4AmbientCol`, `g_v4SkyCol`,
  `g_PanelTransforms`, `g_v4PerPanelData`, `g_vecDirtinessDecalControl`.
- **Live vehicle paint uniforms (§1.4, automatically populated in Garage, Free Roam, Traffic & Shift)**:
  - `g_vec3TintColour2` (`0x7B61CDE7`)
  - `g_vec3TintColour3MinusTintColour2` (`0x0AF8E7CA`)
  - `g_fresnelpower` (`0xA9A5C2FB`)
  - `g_fresnelbias` (`0x00D73B98`)
  - `g_OneMinusFresnelbias` (`0xCF4083FF`)
  - `g_hCustomReflectionAmount` (`0x125C46C9`)
  - `g_hCustomFresnelPower` (`0x5FF45556`, LOD1)
  - `g_hSecondSpecularIntensity` (`0x67AF386F`)
  - `g_hSecondSpecularPower` (`0xBB969B86`)

#### Per-Material `MARP` Uniforms (set by converter per material copy)
- `g_v4DecalMode` (`float4`):
  - `.x` = `alphaClip` (`0.5` for alpha-tested `badge`/`emblem`/`stripe_badge`/`badge2`/`wheel_emblem*`/`cockpit_badge`/`grille*_alpha`/`defrost_lines`; `-1.0` for opaque paint-through `body*`/`weatherstrip`/`race_kit_red`/`cage`/`engine`/`dullplastic`)
  - `.y` = `paintBlend` (`1.0` for `body*`/`stripe_badge`/`badge2`/`emblem`/`weatherstrip`/`race_kit_red`/`cage`/`engine`/`dullplastic`; `0.0` for `badge`/`cockpit_badge`/`brake_badge`/`defrost_lines`/`grille*_alpha`)
  - `.z` = `texelScale` (`PaintScale` / `PristinePaintScale`: `0.5` for `badge`/`cockpit_badge`, `0.13` for `emblem`, `1.0` for `stripe_badge`/`badge2`/`body*`, car `ShaderSettings.xml` override when present)
  - `.w` = `cubeTintScale` (`CubeScale`: `0.8` for `emblem` metallic chrome reflection, `0.0` for non-metallic decals)
- `g_v4DecalFresnel` (`float4`):
  - `.x` = `fresnelF0` (`((FresnelIndex - 1)/(FresnelIndex + 1))^2`: `0.06019` for `1.65`, `0.04654` for `1.55`, or live `g_fresnelbias` when `.w > 0.5`)
  - `.y` = `fresnelScalar` (`1.0` for `badge`/`emblem`/`stripe_badge`/`badge2`/`wheel_emblem*`/`race_kit_red`/`cage`; `0.0` for `cockpit_badge`/`brake_badge`/`weatherstrip`/`engine`/`dullplastic`/`grille*_alpha`/`defrost_lines`)
  - `.z` = `specIntensity` (`SpecularAmount` mapped to DSF light scale: `0.0` for `emblem`, `4.0 * DSF_SPEC` for `badge`/`badge2`/`wheel_emblem_V2`, etc.)
  - `.w` = `useLivePaintFinish` (`1.0` for `body*`/`stripe_badge` to inherit live `SPSP` metallic flop `g_vec3TintColour3MinusTintColour2`, `g_fresnelbias`, `g_hSecondSpecular*`, `g_hCustomReflectionAmount`; `0.0` for fixed Forza clearcoat/matte)

#### Pixel Shader Core (`FORZA_Decal_Full` / `FORZA_Decal_LOD1`)
```hlsl
float4 texRaw = tex2D(g_samDiffuseMap, IN.uv0);
clip(texRaw.a - g_v4DecalMode.x);                 // -1.0 -> never clips; 0.5 -> Forza alpha test

// Exact Xenos PWLGammaToLinear (or pre-linearized atlas; alpha stays linear)
float3 texLin = pwl_to_linear(texRaw.rgb);

// Live DSF vehicle paint (matches GPCH 14/26 metallic flop)
float  ndotv = saturate(dot(N, V));
float3 livePaint = g_vec3TintColour2 + g_vec3TintColour3MinusTintColour2 * pow(ndotv, g_fresnelpower);

// Forza albedo composition (confirmed-static §3.3):
//   badge:       texLin * 0.5
//   emblem:      lerp(livePaint * 0.13, texLin, texRaw.a) * 0.13
//   stripe/body: lerp(livePaint, texLin, texRaw.a)
float3 paintTerm = livePaint * g_v4DecalMode.z;
float3 baseCol   = lerp(texLin, lerp(paintTerm, texLin, texRaw.a), g_v4DecalMode.y);
float3 albedo    = baseCol * lerp(g_v4DecalMode.z, 1.0, g_v4DecalMode.y * step(0.5, g_v4DecalMode.z));

// Diffuse + specular + emblem metallic chrome reflection + Fresnel clearcoat
float3 envCol    = sample_env(R);                 // cubemap on Full, spherical env on LOD1
float3 lit       = albedo * (ambient + sun * ndotl) * ao + specTerm + g_v4DecalMode.w * envCol * texLin;
float  f0        = lerp(g_v4DecalFresnel.x, g_fresnelbias, g_v4DecalFresnel.w);
float  fPow      = lerp(5.0, g_fresnelpower, g_v4DecalFresnel.w);
float  fr        = saturate(g_v4DecalFresnel.y * (f0 + (1.0 - f0) * pow(1.0 - ndotv, fPow)));
float3 finalRgb  = lerp(lit, envCol * reflScale, fr);
```

### 5.3 Dedicated Decal/Badge Atlas vs Crowded `512x512` `Chassis` Atlas (`#315`)

- Because `FORZA_Decal` binds its own `g_samDiffuseMap` sampler per `MACO`,
  Stage 2 does **not** have to squeeze badges and decals into the crowded
  `512x512` `Chassis` atlas alongside engine bays and interior trims!
- Options in Stage 2:
  1. **Direct native `nodamage` DXT5 (`1024x1024`)**: 703/721 cars have native
     `1024x1024` `nodamage.xds` (`1.0x` native scale, 1 MiB DXT5 with mips ->
     zero repacking blur, zero UV chart splitting, and **4x–25x higher badge
     pixel density** than today's `0.20x–0.44x` repacked `512x512` `Chassis`
     atlas, directly fixing `#315`!).
  2. Or a dedicated `512x512` / `1024x1024` `FORZA_Decal` DXT5 atlas holding
     only decal/badge/emblem regions at `1.0x` native texel density (typically
     `< 256 KiB` DXT5 per car because badges occupy a small fraction of
     `nodamage.xds`, while freeing the main `Chassis` atlas for sharper engine
     bays and trim artwork!).
- **Recommended for Stage 2**: Dedicated `FORZA_Decal` DXT5 atlas packed at
  `1.0x` native texel density (capped at `1024x1024`, keeping exact original
  DXT5 RGBA alpha without `fill_transparent` clobbering `a < 16` texels!).
  `wheel_emblem` / `wheel_emblem_V2` sample the wheel texture directly (`1.0x`).

### 5.4 `MODL` Submodel Ordering, `extra` Flags & `dsfcars.asi` Integration

- **Opaque `extra = 0x5`**: All `FORZA_Decal` submodels stay opaque (`extra = 0x5`,
  `rs_alphablendenable = 0`, `rs_zwriteenable = 1`). This uses **0** transparent
  submodel slots (preserving `T <= 11 < 16` across all 721 cars) and writes exact
  clipped depth/shadows via `FORZA_DecalDepth_Dam` (`0xC41D2DA4`) and
  `FORZA_DecalDepth_Undam` (`0x55B3FEFD`).
- **Two-sided grilles (`grille1_alpha`, `grille2_alpha`)**: Set `rs_cullmode = 0`
  (`D3DCULL_NONE`) in `MARP` if needed (restored automatically by `0x00BBC420`).
- **Never emit `rs_zbias` / `rs_zslopebias`**: Confirmed unrestored by
  `0x00BBC420` (§2.1); Forza's badge meshes already stand 1–3 mm proud of body
  panels in model space.
- **`dsfcars.asi` runtime injection**: Mirror the 4 compiled `GPCH` blobs into
  `tools/asi/src/decal_shaders_data.h` and register them in `mod_ssic.cpp`
  under capability `archive.decal_shaders_v1` (identical to
  `lamp_shaders_data.h` / `archive.lamp_shaders_v4`).

### 5.5 Exact Converter Retirements & Cleanups Unlocked by Stage 2

Once Stage 2 (`FORZA_Decal`) ships and is verified across the 721-car roster:
1. **Retire `src/dsfforza/convert/cutout.py` completely** (699 lines):
   eliminates **2.24M synthetic cutout triangles** across the roster, eliminates
   all marching-squares fallback artifacts, and saves **> 2.5 minutes** of CPU
   time on full-roster builds.
2. **Fix `badge_chrome` classification**: remove `badge_chrome` from
   `fm.ALPHA_TESTED` and route it to `CHROME` (`ChromeDiffuseScale = 0.5`,
   `CubeScale = 0.45`, opaque `oC0.w = 1.0`).
3. **Fix `badge` `PaintScale = 0.5` and `emblem` `PaintScale = 0.13` / `CubeScale = 0.8`**:
   handled natively by `FORZA_Decal` `g_v4DecalMode` on 721 `badge` cars and 648
   `emblem` cars.
4. **Restore live garage paint on non-`body` `PAINT_TECHNIQUES`**:
   `emblem`, `stripe_badge`, `badge2`, `weatherstrip`, `race_kit_red`, `cage`,
   `engine`, `dullplastic`, and mixed-alpha `body`/`body_2`/`body_3` patches all
   route to `FORZA_Decal` with `paintBlend = 1.0`, retiring the
   `TODO(fit, #508)` `ART_MIN_OPAQUE = 0.5` workaround in `trim_art.py` for
   paint-blending techniques!
5. **Fix `wheel_emblem` / `wheel_emblem_V2`** (114 cars): route wheel centre
   emblems to `FORZA_Decal` with `clip(a - 0.5)` instead of unclipped quads.

## 6. Stage 2 implementation and verification

### 6.1 Where the wood and stripes come from (confirmed-static)

On the FM4 Country Squire there is no separate wood mesh or wood material
to turn on. The stock carbin's `body` and `body_2` in **both** the body
and trunk sections read the race `nodamage.xds`. The old paint path replaced
their coordinates with a constant pointing at the shared DSF paint block.
The new path takes UV0 from the subsection's vertex pool, applies
`(u * xs + xo, v * ys + yo)` once using its first four UV-transform
fields, and keeps UV1 for DSF. Wheel emblems use the same transform on
their own wheel mesh and `wheel.xds`.

At LOD 1 I sampled the transformed triangle centroids, modulo one, in the
decoded top mip before conversion. These are source measurements. The
mask in the converter uses the whole triangle's bounding box and includes
the neighbouring texels needed by bilinear filtering.

| FM4 car | Section / technique | Triangles | Mean alpha byte | Centroids ≥ 128 |
|---|---|---:|---:|---:|
| FOR_CountrySquire_66 | body / body | 3,055 | 36.3 | 432 |
| | body / body_2 | 1,330 | 248.1 | 1,294 |
| | trunk / body | 181 | 62.1 | 44 |
| | trunk / body_2 | 251 | 246.9 | 243 |
| AMC_Gremlin_73 | body / body | 5,788 | 40.7 | 909 |
| | hooda / body | 368 | 33.6 | 56 |

The Squire's trunk/body_2 centroids passing that check span u 0.712–0.959
and v 0.120–0.176, the short wood rectangle. The long side strips lie in
the body/body_2 range u 0.129–0.981, v 0.293–0.939. That predicts wood with
a light surround on the tailgate as well as on the flanks. The Gremlin
should carry its stripes across the side, rear and hood. Changing the
palette should change the exposed paint without replacing these pictures.
Section 6.4 checks this in DSF.

The test for staying on shared paint is deliberately one-sided. With unit
PaintScale, a summed-area table can prove a UV box contains no nonzero
alpha. An out-of-bounds footprint may wrap and stays on the texture.
A box can include unused texels, so the number routed is an upper bound
on pictures visible in game. Non-unit scales need the shader even at
alpha zero. The XML overrides on CHR_300_12, FOR_Mustang_95, HON_33_Lola_11,
POR_550ASpyder_56 and WIE_GTMF5_11 exercise that distinction.

### 6.2 Material and pass contract (confirmed-static)

* The race pixel programs in §3.3 and the two games' Normal.xml give
  independent ink and paint multipliers. Write T for linear texture RGB,
  a for the texture alpha and P for the live DSF colour. Body artwork uses
  `lerp(P * PaintScale, I, a)` under the DSF paint finish. I is the
  bounded, transmitted ink from §7 for solid body paint and T otherwise. A badge is
  `T * PaintScale` (default 0.5). An emblem is
  `lerp(P * PaintScale, T, a) * PaintScale`, so its two multipliers are
  0.0169 and 0.13 by default. Its extra reflected term uses CubeScale
  (0.8) times T and DSF's linear environment sample, before the Fresnel
  blend. Forza's squared environment term in §3 is in its own transfer
  convention. Wheel emblems use `T * lerp(TintColor, 1, a)`. Per-car
  settings override the defaults. The existing trim specular unit
  conversion remains fitted (#796). No calibration was done on these cars.
* The old badge2 route sampled unrelated nodamage alpha. Both games'
  Shared.zip/textures.xml bind Badge2Sampler to **%CARFOLDER%/badge2.xds**,
  loadFlags !SuperLOD. All five source archives contain it. CAD_CTSV_09
  has 64² BC3 with 1,600 of 4,096 texels at or above 128. AUD_RS6_09,
  MER_SLSAMG_11 and KOE_CCX_06 have 64² BC1 and SUB_WRXSTi_04 has 512×249
  BC1. No BC1 block on those four uses transparent index 3 in three-colour
  mode. Tiling UVs are real here (the Cadillac repeats across about 15
  U periods). The non-power-of-two sheet is resampled at normalized texel
  centres to 512×256 to keep the wrap period and complete BC3 blocks in
  every mip. The extraction has its own stamp so existing caches can pick
  up this file on the next build.
* The vanilla archive's full kind 0 paint uses GPCH 14 (cube), the clean
  kind 2 exterior GPCH 26 (spherical environment and PSSM). See
  `tools/re/gpch.py dump`, GPCH 14 PS 1B046073, GPCH 26 PS 761B0520,
  PixelShader.hlsl line 337. GPCH 14 uses c19, c20, c21 for
  `bias + (1-bias) * pow(1-sat(N·E), power)`. The result multiplies the
  **delta** c12 before adding c11. The metallic equation shown in §5
  omits the bias and reverses the angle. Palette binding is by the names
  in §1. The paint block green is sRGB 198, linear 0.5647115. DDS dwCaps
  bit 0x8000 enables sRGB, so convert Xenos PWL RGB to sRGB bytes once
  and leave alpha linear.
* GPCH 29 PS 290EAF9F, Vehicles_Functions.hlsl lines 191–227, supplies
  the damage map's BA scratch mask, R colour shift and G exposed material.
  The colour passes use the shared scratch and dirt textures, the panel
  data and crushed positions, vehicle sky factor, light map, environment,
  directional and ambient lighting, fog and final tint. GPCH 26/29 shadow
  reception uses the packed-depth comparisons with the four overlapping
  bilinear footprints and distance fade. Full uses distant lighting.
  The finish constants and render paths here cover the tested driving
  passes. Special camera effects and every ambient/weather state have
  not been compared pixel by pixel.
* Three original effects use the standard 32-byte vertex declaration.
  F024A040 and F024A041 are the two colour programs. F024A044 serves both
  depth passes, with damage enabled for C41D2DA4 and disabled for 55B3FEFD.
  See GPCH 48 PS 37133069 and GPCH 53 for normalized view depth, derivative
  bias and successive base-256 bytes divided by 255. Colour and depth
  read the same texture and clip below 0.5 on cutouts. Opaque paint keeps
  the host depth passes. All new submodels use extra 5, no transparent
  slots and no depth bias state. Archive and ASI share one SSIC payload.
  Packages require archive.decal_shaders_v1 independently of lamp optics.
  The lint checks pass identity, texture consistency, alpha/damage flags,
  GPCH and MDID membership, stride and submodel flags.

### 6.3 Size and roster

Pack independent texture families at source density with a BC block of
real border texels. Fall back to the full sheet for wrap or when packing
does not save space. Copy BC3 alpha blocks exactly at the original level.
RGB is recompressed and lower levels use the DDS box filter. The full
entry owns the textures for both entries. If the serialized entry exceeds
the existing VEHC read buffer (0x280000) or MDXN limit, remove the largest
decal texture's finest level and recheck, including after audio. The base
level in that case is filtered, so original alpha bits and fine writing
can be lost. Without this step four of the initial seven conversions failed
the budget even with coarse geometry.

`decal_audit survey` read 723 cached cars, 721 distinct after preferring
FH1, zero errors. For the old path the audit restores the old
badge_chrome and badge2 classifier and runs the old cutter. For the new
path it also counts routes before atlas encoding. 632 distinct cars went
from 49,846 source triangles replaced by 1,227,083 generated triangles
(17 fallbacks) to zero synthetic replacements at the surveyed body LOD.
This counts just the triangles sent to the cutter. It is separate from
the §4 totals over other LODs or builds.

| Direct technique | Distinct cars at surveyed LOD |
|---|---:|
| badge / emblem / badge2 | 704 / 637 / 5 |
| stripe_badge / wheel_emblem | 13 / 119 |
| body / body_2 / body_3 | 570 / 215 / 9 |
| weatherstrip / race_kit_red / dullplastic / defrost_lines | 429 / 8 / 1 / 4 |

All 721 have at least one route. The survey does not build the roster or
measure the final mip choice per car. The plate planner and survey now
share the converter's pre-plate geometry. The residual cutout and trim
paths remain for other techniques. The subsequent race trim pass decodes
the signed grille scale, shared maps, carbon frame and exterior artwork.
See [Native exterior trims](forza-materials.md#native-exterior-trims) for
the coverage and culling limits (#795) and remaining fallbacks (#508).

### 6.4 Checks (confirmed-runtime where noted)

Run IDs below are headless VMware guest series on DSF PC 1.04. Source
measurements are in `out/proof.log`, roster records in `out/rosterFinal`
(including the five fresh badge2 extractions in `out/extraCache`).
The seven final work chunks match the seven in the VM archive byte for
byte. The combined archive grew from 527,585,280 to 529,944,576 bytes
(+2.25 MiB). The compiled effects total 43,972 bytes before SSIC framing.
Five cars took a 512² nodamage mip, two kept a smaller full-density pack.
The three wheel sheets were 5,568, 5,568 and 87,168 bytes including mips.

* `vm1-20261219-200538` / `vm1-20261219-200955`, palette 0, before/after,
  IDs 1–3. The Squire gains the wood on both sides of the doors and the
  tailgate, the Gremlin its stripes. BMW M1 rear badges and wheels also
  draw. Driver private peaks were 1,106 / 1,107 MiB. These are single
  runs, not a throughput measurement.
* `vm1-20261219-201608`, same archive, palette 2. Cream changes to red
  around the wood and red changes to green under the stripes. The wood
  surround and the yellow artwork stay in place. These palettes verify
  live binding, not a measurement of a two-tone angular curve.
* `vm1-20261219-201857` / `vm1-20261219-202123`, palette 2, full visual
  damage on IDs 1 and 2. Scratches cross the wood and stripes and move
  with the crushed panels. The same cars draw the artwork in offline
  kind 0 renders at masks 4, 8 and 16 (source LODs 3, 4 and 5). The M1 has
  40 wheel-emblem triangles in the clean view and 48 at mask 4. At the
  two coarser masks it uses the existing wheel blur representation.
* `vm1-20261219-202902`, badge2 archive. Cadillac, Subaru and Mercedes
  were driven, Audi and Koenigsegg spawned ahead. All six guest runs
  finished without a crash. Verification of clipped shadows is at the
  pass, binding and shader level. The guest photos do not isolate
  individual badge silhouettes in the shadow map.
* `out/rc/final` compares `out/before` and `out/final` on seven cars.
  All draw differently. The exterior cabin budget goes from LOD 1 to
  the chase ring on the Squire and F151, LOD 1 to the whole cabin on
  DBR1, and chase ring to the whole cabin on Gremlin. DBR1 gains white
  roundels that are also in the source render. Its overall comparison
  score rises from 3.762 to 3.862. `out/rc/badgeFinal` isolates badge2
  on its five cars, four visibly different and KOE_CCX_06 alike.
  The last comparison in `out/rc/scales` isolates the non-unit PaintScale
  optimization. Only HON_33_Lola_11 and POR_550ASpyder_56 crossed the
  change threshold (body). All 17 cars built and passed archive lint.

## 7. Body artwork under a single-pigment finish (#804)

### Source and transmission (confirmed-static)

FH1 `PON_FirebirdTransAm_77` has the large gold hood bird. The LOD 1
`hooda/body` draw has 590 triangles, UVs (0.083, 0.498) to (0.409, 0.783).
The most frequent opaque gold in the source artwork is (222, 194, 139).
Xenos piecewise linear decoding gives (0.73998, 0.52004, 0.29423).
The DSF texture already uses the sRGB conversion in §6.2. Shader inputs
are filtered linear samples, which can differ from this source texel.

Replay of the body pixel programs at FH1 0x7A3E8 and FM4 0x16600 used
unit sky, black sun and environment, neutral 0.01 paint, PaintScale 1
and FresnelIndex 1.55. Squaring the outputs to compare linear RGB with
FresnelScalar 0.9 and 0 gave the following ratios (`out/hood-trace.log`).
Both games gave the same result in every channel.

| N·E | Alpha 0 | Alpha 0.5 | Alpha 1 |
| ---: | ---: | ---: | ---: |
| 1 | 0.95813 | 0.95813 | 0.95813 |
| 0.3 | 0.81391 | 0.81391 | 0.81391 |
| 0.1 | 0.45141 | 0.45141 | 0.45141 |

These are the predicted values of `1 - saturate(FresnelScalar * f)`
for the Schlick term f in §6.2. The previous opaque ink ratio was 1
at all angles. The palette's `paint.shade` already includes transmission
on the pigment. Apply it once to the ink before the alpha blend. The
inverse of `clear_coat` gives `FresnelScalar = 0.9 * g_hCustomReflectionAmount`.
Use this only for the live, unclipped body program with palette power 5.
Fixed finishes and layered paint keep their existing equations. Clipped
`stripe_badge` also transmits ink in Forza, but its CTAB defaults (index
1.65, scalar 1) differ from the live body contract. Applying the live
palette scalar would conflate those finishes. Its existing ink mismatch
remains tracked in #806. Coverage, wear, reflections and highlights
are unchanged.

### Why the bird glows (confirmed-runtime, PC 1.04)

VM1 `vm1-20261220-020553`, `observe-20.png`, hood camera, frame 3171,
FH1 first finish (#0f140d). LOD1 PS 02637AEB drew 3,887 primitives with
c41 = (1,1,1,1), c36 = 0 and the bird in s0, a 512² sRGB BC3 atlas.
The coat alone transmits 95.8% at normal incidence. In the uniform
gold patch x=[440,446), y=[470,476), scene Y601 was 1.46070 and bloom
added 1.25158. The display showed (246,240,213). In a black gap in the
left wing x=[452,460), y=[408,416), the bright-pass alpha was zero but
its accumulated alpha was 1.2615. Scene Y601 was 0.01001 and bloom
added 0.46296. The predicted display went from (35,43,46) without
bloom to (218,191,137) with it. The capture measured (217,191,136).
Light spreads from adjacent artwork even onto pixels below onset.

Adopt the same conversion choice as `paint-re.md` §9 on the straight linear
ink after material tint and scale, before transmission. P and Q are the
ClearDay maxima in Y601 and Y709 for this RGB. Six additive passes in
both RGB and alpha and the 0.1 tint give gain 3.6 for a uniform field.
At P ≤ 0.7 the multiplier is 1. Above onset it is
`min(1, 1.7/P, (5/(1.625*Q) + 3.6*0.7/P)/4.6)`. For the source gold,
P = 1.947989 and Q = 1.917579 give 0.63005. The factor preserves RGB
ratios. Protecting luminance at reference adaptation La = 0.2 and treating
each material as a broad uniform panel are conversion choices. The bound
is derived under those assumptions. It acts before coverage, so a thin
line or a half-covered edge over black can darken more than its blended
brightness alone requires. It does not limit light arriving from nearby
pixels or glints. Dimming neighbouring ink can reduce that contribution
in a gap. No post-processing setting changes.

### Scope and replay

Of 721 source models (175 FH1, 546 FM4, including DLC), 712 had selected
body triangles at LODs 1, 3, 4 or 5. Across the 4,204 factory slots after
palette selection, 4,073 on 704 models can enter this branch, including
eight zero-reflection slots. 701 models have an eligible nonzero coat.
No power-5 entry had a nonzero TwoToneScale or MetalScale. These are
eligibility counts. Transparent ink and dark artwork can leave pixels
unchanged (`out/full-roster.json`).

Full and LOD1 pixel programs 69B729D2 and C0A61576 use 169 and 280
instruction slots respectively, up from 124 and 236. Texture reads
stay at 5 and 14. Both vertex programs and the other 12 effects in
00a5f014 were unchanged. Replaying the 34 instructions of the new
branch over a 17³ RGB grid plus the source gold with varying Fresnel
terms agreed with `paint.diffuse_scales` and transmission to within
1.33e-7 in both programs (`out/pscheck.py`).

The five paired vehicle chunks in `out/before` and `out/bounded` were
identical. The two SSIC effects increased the archive by 4,096 bytes.
`render_compare` skipped all five by digest, so the two versions of
the physical renderer also ran independently on the same views
(`out/direct`). Changed pixels and maximum 8-bit channel differences
were 36,616 / 72 on the 1977 hood, 32,294 / 51 on the 1969 stripes,
50,465 / 129 on the Squire wood, 944 / 4 on the 370Z side and zero
on the Beetle. These offline renders isolate surface shading. The VM
captures include the game's spatial bloom.

The separate garage path (`gui_assets.render_car`, default camera and
1,000² frame, cropped before composition) used the live reflection in
`picture_paint`. The same five cars in the same order changed 20,464,
7,657, 27,322, 403 and zero RGB pixels with maximum channel differences
87, 108, 114, 2 and zero. All alpha images and crop dimensions matched
(`out/garage.jpg`). Authored thumbnails bypass this render.

## 8. Clipped `stripe_badge` clear-coat transmission (#806)

### Source shader and defaults (confirmed-static)

Disassembling and replaying `stripe_badge` in `shaders_v16.fxobj`
(FH1 `0xDDABC`, FM4 `0x3F4F4`) with `tools/re/forza_lens.py Forza.run`
confirms that its pixel program shares the exact `body` shading equations
and CTAB defaults, differing only in writing `oC0.w = T.a * alphaDirtAmount.x`
for alpha clipping/blending. Unlike `body`, `stripe_badge` has no entry in
any `Shared.zip` XML (`Normal.xml`, `Metallic.xml`, `Matte.xml`, `Slod.xml`)
in either game. Its defaults therefore come strictly from the CTAB:
`FresnelIndex = 1.65` (`F0 = (0.65 / 2.65)^2 = 0.06016376`),
`FresnelScalar = 1.0`, `PaintScale = 1.0`, `SpecularAmount2 = 1.0`
(masked by `1 - T.a` when `specular2Everywhere == false`, so zero on opaque
ink), and `SpecularAmount3 = 0.0`.

Replaying opaque `(222, 194, 139)` and fractional coverages (`0, 0.5, 0.75, 1.0`)
with unit ambient, zero sun and environment, and `PaintScale = 1`, dividing
squared linear RGB at default `(1.65, 1.0)` by `FresnelScalar = 0`, gives
the exact `1 - saturate(FresnelScalar * (F0 + (1 - F0) * (1 - N·E)^5))`
transmission curve on both games at every coverage:

| N·E | Default `(1.65, 1.0)` / `FresnelScalar = 0` | `F` reflection |
| ---: | ---: | ---: |
| 1.0 | 0.93984 | 0.06016 |
| 0.5 | 0.91047 | 0.08953 |
| 0.3 | 0.78188 | 0.21812 |
| 0.1 | 0.38487 | 0.61513 |

### Roster overrides and DSF separation

Scanning all 723 cached car folders finds 14 source models (3 FH1, 11 FM4)
with 4,765 selected `stripe_badge` triangles across LODs 1, 3, 4 and 5:
13 use the CTAB defaults (`f0 = 0.060164`, `scalar = 1.0`), and 1
(`FOR_SVTRaptor_12`) overrides `<stripe_badge>` in `ShaderSettings.xml` with
`PaintScale = 0.1`, `FresnelIndex = 1.0` (`f0 = 0.0`), `FresnelScalar = 0.0`.
(`POR_CarreraRS_73` sets only `MinShadowValue = 0`; `FOR_RS200Evolution_87`
and `RUF_Rt12R_11` set colour tags without Fresnel overrides.)

`decals.spec` now populates `g_v4DecalGloss = (0, 1, f0, scalar)` from
`stripe_badge`'s CTAB defaults and per-car overrides. In `FORZA_Decal_Full`
(PS `F9C6585B`, 176 slots, +7) and `FORZA_Decal_LOD1` (PS `2CE12909`, 287
slots, +7), clipped paint-mode submodels (`g_v4DecalMode.w && g_fAlphaClip >= 0`)
share `inkScale(ink)` with §7, transmit both `ink` and the underlying
untransmitted live pigment (`g_vec3TintColour2` when `g_fresnelpower == 5`)
by `1 - F`, and reflect with `reflected * F` instead of the body's live
`coat`. `car_render._decal_base` and `_shade_physical` mirror this split.
Alpha clipping (`g_fAlphaClip = 0.5`) and `FORZA_DecalDepth` depth/shadow
coverage are unchanged.

### Verification (confirmed-runtime, PC 1.04)

- `render_compare diff` (`out/rc/stripe-clearcoat-806`, 6 cars: 5 affected +
  control `PON_FirebirdTransAm_77`): 4 chunk-changed, 2 unchanged
  (`FOR_SVTRaptor_12`, control `PON_FirebirdTransAm_77`). Only the `badges`
  region changed: `BMW_M5_95` error improved `0.633 -> 0.515` (`front3q`
  structure `0.564 -> 0.872`, `front` `0.488 -> 0.750`); `POR_CarreraRS_73`
  `badges` improved structure across `front` (`0.981 -> 0.983`), `rear`
  (`0.990 -> 0.994`), `rear3q` (`0.980 -> 0.990`), and `front3q`
  (`0.919 -> 0.924`).
- Paired headless VM2 runs (`vm2-20261221-052037` before vs
  `vm2-20261221-052358` after, `IDs 1–4`, `-Palette 0`, `-Views left,front`):
  0 crashes, Driver.exe private peaks 1,277 / 1,276 MB, GPU 401 / 392 MB.
  On `POR_CarreraRS_73` chase (`observe-15.png`), the 506 dark pixels of the
  rear `P O R S C H E` `stripe_badge` lifted from mean RGB `(68.7, 70.3, 74.3)`
  to `(83.9, 84.2, 87.1)` from its own `1.65 / 1.0` clear-coat reflection,
  matching `render_compare`'s predicted lift (`L 8.6 -> 13.7`). `FOR_SVTRaptor_12`,
  `BMW_M5_95`, and `CIT_DS4_11` rendered cleanly with zero artefacts.

For a prediction at the actual view, project the hood UVs with frame
3171's panel transforms, bilinearly sample s0 and apply the two factors
per pixel. Gold at UV (0.22261, 0.55569) has mean byte RGBA
(222.04, 194.06, 156.10, 254.78) and N·E 0.9354. Scale 0.61450 and
transmission 0.95813 predict scene Y601 of 0.8600. The pale detail
x=[446,452), y=[310,316) has mean RGBA (224.53, 211.29, 180.37, 234.08)
and N·E 0.8547. Scale 0.52994 and transmission 0.95808 predict 0.8237
from 1.62698. These estimates assume the scene radiance is all ink.
Unscaled reflection and underlying paint can leave a residual. The
gap has no ink and should keep its local scene luminance. Its incoming
bloom should fall as the surrounding bright-pass alpha falls.

### Matched capture (confirmed-runtime)

The first launch stopped before the probe in Story load. The automatic
retry `vm1-20261220-023949` ran the same FH1 finish with PS C0A61576
(c41.w = 1). Compare `observe-07.png` and `observe-09.png` against
`vm1-20261220-020553`. The adaptation values were 0.11653 and 0.11069
before and after. The table uses `tools/re/paint_model.py bloom` with
the captured scene, bloom and particle textures. Values are linear Y601.

| Sample | Scene before | Scene after | Bloom before | Bloom after |
| --- | ---: | ---: | ---: | ---: |
| Hood gold, f3171 → f3084 | 1.46070 | 0.85198 | 1.25158 | 0.22022 |
| Pale feather detail | 1.62698 | 0.83336 | 0.85079 | 0.14550 |
| Black wing gap | 0.01001 | 0.01048 | 0.46296 | 0.08460 |
| Black above artwork | 0.00874 | 0.00882 | 0.00047 | 0.00011 |
| Front gold, f3306 → f3220 | 1.52369 | 0.85666 | 0.88704 | 0.11679 |
| Front gap | 0.07535 | 0.07622 | 0.70636 | 0.08619 |

The front rectangles were [435,445) × [486,493) and [440,452) × [510,516).
The measured hood scene values were within 0.010 of both predictions.
The gap kept a zero bright-pass weight. The light received there from
the surrounding feathers fell by 82% and its displayed RGB went from
(217,191,136) to (89,81,69). Both views show the dark gaps again.
See [matched images and measurements](https://github.com/xob0t/driversf-forza/issues/804#issuecomment-7876893068).

## 9. Bucket `0x29` (`grille1_alpha` / `grille2_alpha`) render states and fractional coverage (#795)

### 9.1 Static RE of FH1 & FM4 `default.xex` and `shaders_v16.fxobj` (`confirmed-static`)

Disassembling both decrypted `default.xex` images (`out/re3b/{fh1,fm4}/image.bin`)
against each game's D3D9 render-state setter table (`FH1 0x8328CE00`,
`FM4 0x82D74820`) and both `shaders_v16.fxobj` archives resolves the two open
items in #795:

| Render State | FH1 setter (default) | FM4 setter (default) | Bucket `0x29` (`grille1_alpha` / `grille2_alpha`) |
|---|---|---|---|
| `D3DRS_CULLMODE (0x38)` | `0x8244CE10` (`6`) | `0x823505F8` (`6`) | **`2` (`D3DCULL_CW`, single-sided back-face culled)** |
| `D3DRS_ALPHABLENDENABLE (0x3C)` | `0x8244CCD8` (`0`) | `0x82350618` (`0`) | **`1`** (`FH1 0x82DA8E74`, `FM4 0x82901128`) |
| `D3DRS_HIGHPRECISIONBLENDENABLE (0x134)` | `0x8244CD80` (`0`) | `0x82350568` (`0`) | **`1`** (`FH1 0x82DA8E80`, `FM4 0x82901134`) |
| `D3DRS_SRCBLEND (0x48)` / `DESTBLEND (0x4C)` / `BLENDOP (0x50)` | `0x824562C8` / `0x82456348` / `0x823EE5E0` | `0x823676F0` / `0x822D2E40` / `0x82392680` | **`6` (`SRCALPHA`) / `7` (`INVSRCALPHA`) / `0` (`ADD`)** |
| `D3DRS_ALPHATESTENABLE (0x60)` | `0x824565D0` (`0`) | `0x8235B148` (`0`) | **`0`** |
| `D3DRS_ALPHATOMASKENABLE (0x150)` | `0x8244E2E0` (`0`) | `0x8235C5E0` (`0`) | **`0`** (`1` is set only for `"defrost_lines"`) |
| `D3DRS_ZWRITEENABLE (0x30)` | `0x824551C0` (`1`) | `0x823548A8` (`1`) | **`1`** (bucket `0x29` clears to `0` at `FH1 0x82DA13DC` / `FM4 0x828FAB08`, then immediately restores `1` for `stristr(name, "grille") \|\| stristr(name, "blur_rim")` at `FH1 0x82DA13F0`–`0x82DA143C` / `FM4 0x828FAB1C`–`0x828FAB68`) |

1. **Per-technique effect blocks & microcode**: `grille1_alpha`
   (`FH1 ps=0xD803C`, `FM4 ps=0x39888`) and `grille2_alpha` (`FH1 ps=0xD8AF4`,
   `FM4 ps=0x3A640`) have empty pass render-state blocks (`rs={}`) and zero
   `kill`/`clip` instructions in Xenos microcode. They write
   `oC0.rgb = sqrt(lit)` and `oC0.w = tex.a * GrilleColor.a * alphaDirtAmount.x`,
   where `GrilleColor.a = 1.0` and `alphaDirtAmount.x = 1.0` across `Normal.xml`
   and all 30 car `ShaderSettings.xml` overrides.
2. **Exact source cull state (`D3DCULL_CW`, single-sided)**:
   - Main camera pass setup (`FH1 0x82DA8CB0`, cull LUT `0x8223EBD0`;
     `FM4 0x82900F58`, cull LUT `0x8214FC20`) binds `D3DRS_CULLMODE = 2`
     (`D3DCULL_CW`); `6` (`CCW`) is used only for mirrored reflections and `0`
     (`NONE`) only for shadow/depth passes.
   - Bucket `0x29` setup (`FH1 0x82DAA960` at `0x82DAAACC`, jump table
     `0x8223EBE8`; `FM4 0x82902500` at `0x82902660`, jump table `0x8214FC30`)
     sets only the alpha-blend bit (`0x2E4 |= 0x80` in FH1; `0x24C |= 0x80` in
     FM4), leaving the two-pass glass flag (`0x2E7 & 0x04` / `0x24F & 0x10`) at
     `0`. Inside the per-submesh draw loop (`FH1 0x82DA1148`, `FM4 0x828FA8A8`),
     the inside-out glass draw (`CULLMODE=6`, draw, `CULLMODE=2` at
     `FH1 0x82DA1450`–`0x82DA1578`, `FM4 0x828FAB7C`–`0x828FAC80`) does not
     execute for bucket `0x29`.
   - The sole two-sided override in the submesh draw loop (`CULLMODE = 0`,
     `ALPHATOMASKENABLE (0x150) = 1`, `ALPHABLENDENABLE = 0` at
     `FH1 0x82DA15F0`–`0x82DA161C`, `FM4 0x828FACF8`–`0x828FAD24`) is gated
     exclusively on `"defrost_lines"` (material flag `+0x85` at `FH1 0x82D93E18`,
     `+0x75` at `FM4 0x828EE9B8`), not `grille1_alpha` / `grille2_alpha` (flag
     `+0x86` at `FH1 0x82D93F68`, `+0x76` at `FM4 0x828EEB08`).
   - All remaining car-renderer `CULLMODE = 0` calls are unrelated
     (`FH1 0x82D951E0` / `FM4 0x828F5F20` occlusion-box query; `FH1 0x82D970E0`
     / `FM4 0x828F0CD8` caliper tint).
   - Both games therefore draw `grille1_alpha` and `grille2_alpha`
     **single-sided back-face culled (`D3DCULL_CW`)**, matching DSF's
     `rs_cullmode = RS_CULL_CW (2)`.

### 9.2 Shared texture mipmaps and 723-car roster survey

Both games ship byte-identical 64×64 BC3 4-mip sheets:
- `grille1_alpha.xds`: mean alpha `0.324`; fractional texels (`1..254`): mip 0
  `18.4%`, mip 1 `25.8%`, mip 2 `50.8%`, mip 3 `75.0%` (max `226`).
- `grille2_alpha.xds`: mean alpha `0.238`; fractional texels (`1..254`): mip 0
  `13.0%`, mip 1 `19.7%`, mip 2 `41.4%`, mip 3 `68.8%` (max `161`).

Binary `clip(t.a - 0.5)` dropped almost the entire mesh on mip 2–3 (chase
distance), leaving sparse speckles over the intake covers on `POR_CarreraGT_03`
and harsh moiré on `RUF_Yellowbird_87` and `AST_DBS_09`.

Surveying all 723 cached car folders (`175` FH1 + `548` FM4):
- **34** cars contain `grille1_alpha` / `grille2_alpha` in the main `.carbin`
  (all 34 on race LODs 1/3/4/5; 33 at LOD 1; **30** stock cars after
  `vanilla_sections` excludes upgrade-only sections on `SCI_FRS_13`,
  `POR_911Turbo_82`, `POR_CarreraRS_73`, and `TOY_CelicaST185_90`).
- **108** cars contain `grille1_alpha` / `grille2_alpha` in non-body
  (`*_cockpit.carbin`) meshes.
- **0** reversed triangles (`dot(face_n, vert_n) < 0`) across all 33 LOD 1 cars.
- **Transparent submodel headroom (`T < 16`, §2.3)**: across all 34 built cars
  in the roster, peak pre-change `T` is `9` (full: `AST_VantageV600_98`) / `8`
  (exterior: `POR_911Turbo_82`). Adding 1–2 alpha-grille submodels yields
  `T <= 10` (**>= 5 slots headroom**, 0 overflows).

### 9.3 DSF engine mapping and shader encoding (`confirmed-static`)

- `Driver.exe` 1.04 (`0x00BC2200`) has no `D3DRS_ADAPTIVETESS_Y` / ATOC state.
  When `rs_alphablendenable = 1` (`0x00BC2308`), it sets
  `D3DRS_SEPARATEALPHABLENDENABLE (0xCE) = 1`, and `0x00BBC420` automatically
  restores RGB/alpha blend states, cull mode, `rs_zwriteenable`, and
  `rs_alphablendenable` after each draw.
- Colour passes of `grille1_alpha` / `grille2_alpha` now route as transparent
  (`MODL` `extra = 0x7`, `optics_order = -3` strictly before lamp optics
  `-2..3` and outer glass `4`, matching Forza bucket `0x29 < 0x2A..0x3E`) with
  MARP render states `rs_alphablendenable = 1`, `rs_srcblend = RS_BLEND_SRCALPHA (4)`,
  `rs_destblend = RS_BLEND_INVSRCALPHA (5)`, `rs_blendfunction = RS_BLENDOP_ADD (0)`,
  `rs_srcblendalpha = RS_BLEND_ZERO (0)`, `rs_destblendalpha = RS_BLEND_ONE (1)`,
  `rs_blendfunctionalpha = RS_BLENDOP_ADD (0)` (preserving the underlying opaque
  surface's depth-in-alpha `RT.a = 1 - z/w`), `rs_cullmode = RS_CULL_CW (2)`,
  `rs_zwriteenable = 0`, and `SortMode = 1`.
- Keeping `rs_zwriteenable = 0` in DSF's transparent pass prevents `t.a == 0`
  mesh holes from writing depth that would occlude transparent lamps or glass
  behind the grille, while opaque intake/engine/backing geometry is already
  present in the Z-buffer from `extra = 0x5` and outer glass/lamps draw after.
- Depth/shadow passes (`0xC41D2DA4`, `0x55B3FEFD`) still run on `extra = 0x7`
  submodels (`Driver.exe 0x006C2625`–`0x006C2666`), so they retain
  `FORZA_DecalDepth` with `g_fAlphaClip = 0.5` and `SortMode = 0`.
- `FORZA_Trim_Full` (PS `E661D3C2`, 123 slots, +52 B) and `FORZA_Trim_LOD1`
  (PS `2E73B320`, 231 slots, +52 B) use a 3-way backward-compatible
  `g_fAlphaClip` contract: `< 0` = opaque trim (`RT.a = 1 - z/w`), `== 0` =
  fractional alpha-blended coverage (`RT.a = t.a`, no `clip`), `> 0` = legacy
  binary alpha clip (`clip(t.a - g_fAlphaClip)`, `RT.a = 1 - z/w`) so
  pre-existing `.dsfcar` packages continue to work unchanged.

### 9.4 Verification (`confirmed-runtime`, PC 1.04)

- **`render_compare diff`** (`out/rc/grille-alpha-795`, 6 cars: 4 exterior
  `grille*_alpha` + 2 controls `FER_F50_95` and `BMW_M3E30_91`): 4 drawn
  differently, both controls alike:
  - `AST_DBS_09`: `cabin front day/day_lit 61%`, `cabin front3q day 24%`
  - `POR_CarreraGT_03`: `cabin rear3q day/day_lit 56%`, `cabin rear day 14%`
  - `HEN_VenomGT_12`: `cabin rear3q day/day_lit 11%`, `rear_lamps rear3q day 8%`
  - `RUF_Yellowbird_87`: `trims rear3q day/day_lit 4%`, `trims side day 3%`
  - Diff outlines land strictly on the alpha-grille meshes; `FER_F50_95` and
    `BMW_M3E30_91` are pixel-identical.
- **Paired headless VM2 runs** (`vm2-20261221-083014` before vs
  `vm2-20261221-083334` after, `IDs 1–4`, `-Palette 0`, `-Views left,front`,
  `-ShotSeconds 3`): 0 crashes; peak Driver.exe private 1,281 / 1,276 MB, GPU
  395 / 394 MB.
  - `POR_CarreraGT_03` (`observe-02.png`): sparse black speckles over the bare
    rear-deck intake domes are replaced by continuous, anti-aliased woven wire
    mesh with the intake covers visible underneath.
  - `RUF_Yellowbird_87` (`observe-22.png` / `observe-23.png`): jagged moiré on
    the rear fender intake becomes uniform fine mesh.
  - `AST_DBS_09` (`observe-17.png`): spotted hood vent aliasing becomes smooth
    mesh.
  - `HEN_VenomGT_12` (`observe-08.png`): smooth fine mesh across the rear deck
    louvers and CHMSL (`trunk/tail_light` `FORZA_LampBacking_Full` opaque behind
    `trunk/grille2_alpha` transparent), eliminating fake binary polka-dot holes
    over the glowing brake light with zero sorting or culling defects.

## 10. Factory liveries (#1201)

### Stock race paint and decals (confirmed-static)

The paint equations in §3.3 include a stock race branch. In both games
`shaders_v16.fxobj` assigns pixel boolean b6 to `psIsStockRaceCar`.
Xenos has separate VS and PS halves in the boolean register file. Decoding
the conditional execs and jumps in all car passes and looking up PS index
minus 128 in that pass's CTAB gives `psIsStockRaceCar` for all 105 FM4
and 29 FH1 references to b134. The same mapping gives `premultipliedAlpha`
for b129 where declared. Inspect with `tools/re/fxl.py dis FILE liveryBadge --vs`
and repeat for `body`.

* `liveryBadge` (FM4 PS 0x3bf5c, FH1 0xda0bc) starts with
  `cjmp 4 if b134`. Fallthrough executes `kill_gt 0, -1`, discarding
  the entire draw. This is the only such stock draw gate in the car passes.
  The stock path reads `baseSampler` at s0 (FM4 `tfetch r7.zwyx, r0.xyx, tf0`).
  It skips the alpha multiplication and palette add at FM4 CF11/14 and
  FH1 CF12/15. Colour is straight PWL RGB times `PristinePaintScale`
  (FM4 c85, FH1 c169). Output alpha is texture alpha times
  `alphaDirtAmount.x`. The clean port uses the existing badge coverage
  and depth test (§§3.2, 6), including the same 0.5 cutout approximation.
  The gloss inputs from both games' `Shared.zip` car `Normal.xml` are
  specular 0, power 128, Fresnel index 1.55 and scalar 0.3.
* `body` (FM4 PS 0x16600, FH1 0x7a3e8) samples **before** the stock
  branches. FM4 VS 0x51ac computes `r5.xy = r0.yz * c124.yw + c124.xz`
  (`uv1CompressionFactors`, first UV set in the carbin), then exports
  `oT0 = r5`. PS CF0 reads `tfetch r10.xyzw, r0.xyx, tf0`. CF7 and CF9
  run only for `!b134`. Even a zero-alpha texel supplies the full stock
  pigment. Dropping those triangles to shared garage paint loses the artwork.
  The DSF decal mode already separates pigment blending from the clear coat.
  Turn off blending and keep the coat. `stripe_badge` still clips.
* Replayed both games with `tools/re/forza_lens.py` and `xenos.Machine`
  using white sky, no direct light, reflection or Fresnel, red paint at
  scale 0.5, green stripe, `PristinePaintScale` 0.25 and texture RGB
  (0.5, 0.75, 1). At alpha 0, 0.5 and 1, squared stock output was
  (0.2483, 0.4985, 1) for `body`, `body_2`, `body_3`, `cockpit_body`,
  `headlight_paint`, `lights_body` and `stripe_badge`. Non-stock outputs
  were (0.5, 0, 0), (0.375, 0.375, 0) and (0, 1, 0). Stock `engine`,
  `cage`, `weatherstrip`, `race_kit_red` and `liveryBadge` gave
  (0.0621, 0.1246, 0.25) at all three alphas. Only the badges kept
  texture alpha in these groups. Repeating `liveryBadge` at unit scale
  with either b129 value produced the same straight RGB. The other
  b134 references such as `frame`, `interior` and `defrost_lines` do
  not introduce a stock draw or a palette term to disable here.

### Selecting the atlas

FM4 0x82407bbc–0x82407c0c and FH1 0x82543894–0x825438e8 query
`SELECT HasRaceLivery FROM Data_Car WHERE Id = %d` and store the equality
test against 1 at +0x5d. FM4 0x828499d0 copies this byte to +0x1f4.
This is evidence for stock source data, separate from the shader CTAB.
The entire run-time path to the constant upload has not been traced.
The port selects the factory car. It has no player livery to upload.

Join the media row to `Combo_Colors.Ordinal = Data_Car.Id`, using the
merged DB for DLC. Accept only a nonempty set of bases all naming
`nodamage.tga` case-insensitively. Each of the 148 qualifying cars has
exactly one colour row. The main and cockpit files are `nodamage.xds`
and `nodamage_LOD0.xds` (see `forza-materials.md`, “How FH1 binds
textures”). Exterior cockpit sections keep their shader. Cabin `body`
becomes `cockpit_body`, which still reads `baseSampler` (128 triangles
on the Transit). Cabin badges instead use `CockpitInteriorHiSampler`.
Never bind a livery slot to cabin artwork. Opaque paint and clipped ink
can occupy the same sheet, so only clipped draws use its alpha mask.

The sole flagged exception is `KOE_Agera_11`. FH1 ordinal 1397 has seven
different bases. Sequence 1 uses `nodamage_darkGrey.tga`, whose XDS
SHA-256 begins 0c27facad3291625. The plain file cached by `port_car`
starts e805d39980477e5e. Neither UV span nor the presence of a flag
establishes that the cached sheet represents all finishes. Leave its 64
stock LOD1 and 140 cockpit slot triangles alone pending #1209. Missing
data and the absence of a race flag also keep the original route.

### Roster and prediction check

Surveyed the 721 FH1/FM4 ports including DLC, selecting vanilla sections
before planning. 119 main carbins contain the technique, 115 have it on
stock LOD1. The old plan drew zero. The new counts below are before
visibility culling and chase cabin replacement. Cockpit counts include
the existing bilinear alpha support test.

| LOD | Cars with factory badge routes | Triangles |
| --- | ---: | ---: |
| 0 (cockpit) | 81 | 25,138 |
| 1 | 108 | 41,224 |
| 2 | 108 | 29,068 |
| 3 | 107 | 22,816 |
| 4 | 105 | 18,509 |
| 5 | 76 | 7,710 |

109 distinct cars gain a badge route. `POR_31_911GT3RSR_05` adds 20
cockpit-only triangles. `NIS_24_GTR_08` has 174 with no surviving alpha.
The six unflagged main LOD1 cases are the Scirocco R, Gremlin, AMR-One,
CR-Z, Hornet and GS350. Two further cockpit-only exclusions are
`MAS_MC12Corsa_08` and `FOR_MustangBoss302_13`. No cockpit livery
subsection was in a gauge, needle or cabin section.

All 148 single-base race cars (144 FM4, four FH1) use body RGB. Of
1,321,793 LOD1 body-family triangle centroids, 1,275,615 sample alpha
zero. Rasterizing those body meshes with transformed UV0 on the source
atlas for all 148 showed continuous artwork, including the BMW art cars,
the Radical's green and white and the Vipers' navy (#91) and yellow (#93)
roofs. On both Vipers the white circles and green panels are on the body.
Eight hood and twelve body decal centroids hit the separate number patch
identified in #1201. LOD1 adds 866 (#91) and 1,072 (#93) badge triangles.
The exterior cockpit view retains 280 after visibility culling on each.
Of the other stock RGB techniques only `weatherstrip` and `race_kit_red`
occur in the surveyed stock draws at LOD0/1/3/4/5 alongside the body
family and livery badges.

### Main-carbin panels seen from the cockpit

The cockpit entry combines two sources. The LOD0 carbin has the cabin
remap above. The shell seen through the windows consists of retained
main-carbin sections at their own LOD (see `cockpit.md`, #1035). A
stock shell draw therefore uses the same transformed UV0 and stock
shader branch as that main-carbin draw in the exterior. Its vertices
address `nodamage.xds`, including the original BC3 alpha blocks for
cutouts. Keep this sheet separate from `nodamage_LOD0.xds`, as for
promoted pop-up panels. The same distinction applies to the Lights
family. A stock weatherstrip uses this UV too, bypassing the shell's
flat trim colour. The LOD0 classifier skips only keys from its own
sections. The reference renderer also distinguishes direct RGB and
remapped cabin materials in its cache, even for the same technique.

Prediction checked on all 148 qualifying cars. With the default LOD1
shell and stationary cockpit occluders, every car retained stock shell
triangles. The previous cockpit plan routed none of them. The table
counts triangles after the converter's 256 × 256 cube-face visibility
test and before geometry simplification. The test also keeps near-eye
geometry and one ring of neighbours. The second row uses the default
head offsets without a host-specific VO3D.

| Eye samples | Opaque stock RGB | Badge triangles kept | Cars with badges | Badge triangles culled by alpha |
| --- | ---: | ---: | ---: | ---: |
| Forza eye | 66,990 | 1,519 | 55 | 85 |
| Head movement volume | 176,613 | 4,689 | 76 | 341 |

At the eye the 2013 #93 Viper has 137 body, 16 weatherstrip and 12
badge triangles on this shell. The #91 has 128, 16 and 12. The Radical
SR8 LM has 1,771 in total. The 2000 Dodge #91 keeps 342 of 358, with
16 transparent badge triangles excluded. Its head movement volume
adds 26 visible badge triangles. A host's camera offsets and animated
occluders can change these counts in a built car.

