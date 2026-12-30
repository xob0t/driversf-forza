"""Native DSF custom GPCH shaders for Forza multi-layer lamp optics.

Stock Driver.exe 1.04 natively loads custom GPCH fx_2_0 shaders appended to SSIC
(DRSP[0] + DRSP[4]/MDID; 0x00BB9F40, D3DXCreateEffect at 0x00BC4306) and applies
arbitrary D3D9 blend equations and culling via MARP type-11 render-state records
(0x00E985C4 blend LUT, 0x00E98600 cull LUT, auto-restore 0x00BBC491;
research/forza-lenses-re.md section 8).

Nine shaders reproduce Forza's lamp stack on the GPU (v4, capability archive.lamp_shaders_v4):
  - FORZA_LensMultiply     (0xF024A011): detail_glass_* pass 0 (DESTCOLOR, ZERO)
  - FORZA_LensReflect_Full (0xF024A012): detail_glass_* pass 1 (ONE, ONE, cubemap)
  - FORZA_LensReflect_LOD1 (0xF024A013): detail_glass_* pass 1 (ONE, ONE, spherical env)
  - FORZA_LampCover_Full   (0xF024A034): glass / lights_glass cover (ONE, INVSRCALPHA premul, cubemap)
  - FORZA_LampCover_LOD1   (0xF024A035): glass / lights_glass cover (ONE, INVSRCALPHA premul, spherical env)
  - FORZA_LampBacking_Full (0xF024A036): opaque backing lamp / reflector / opaque lights_gls_* (cubemap)
  - FORZA_LampBacking_LOD1 (0xF024A037): opaque backing lamp / reflector / opaque lights_gls_* (spherical env)
  - FORZA_LampGlass_Full   (0xF024A038): translucent lights_gls_* / reflector (ONE, INVSRCALPHA, cubemap)
  - FORZA_LampGlass_LOD1   (0xF024A039): translucent lights_gls_* / reflector (ONE, INVSRCALPHA, spherical env)

FH4 adds four independent programs (archive.lamp_shaders_v5):
  - FORZA_EmissiveLensReflect_Full / LOD1 (0xF024A03A/B) add controlled glow to pass 1.
  - FORZA_FH4LampBacking_Full / LOD1 (0xF024A03C/D) use the FH4 metallic/dielectric BRDF.

Compiled fx_2_0 GPUS bytecode blobs live alongside this module in ``shaders/``
with a SHA-256 manifest, and the serialized GPCH CHNKs are mirrored to
``tools/asi/src/lamp_shaders_data.h`` (for ``dsfcars.asi`` runtime SSIC
injection in ``.dsfcar`` package mode). Runtime builds, CI, and end users need
zero ``d3dx9_36.dll`` dependency. Rebuild them after editing HLSL via:

    uv run dsff lamp_shaders compile
"""

from __future__ import annotations

import argparse
import copy
import ctypes
import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.convert import dash_shader, decal_shaders, wheel_shaders
from dsfforza.convert import forza_materials as fm
from dsfforza.formats.chnk import Entry, child, leaf_bytes, write_chunk

SHADERS_DIR = Path(__file__).resolve().parent / "shaders"
MANIFEST_PATH = SHADERS_DIR / "manifest.json"
ASI_HEADER_PATH = REPO / "tools/asi/src/lamp_shaders_data.h"

# Shared cubemap texture UID used by vanilla GLOBAL_Glass (Full) in SSIC.
SHARED_CUBEMAP_UID = bytes.fromhex("00122b6970fa1227")
# Shared damage/broken-lamp decal normal map UID in SSIC (1024x1024 DXT5; alpha = broken-lamp shatter mask).
SHARED_DECAL_NORMAL_UID = bytes.fromhex("00122b6db3fa1227")

# Vanilla Lights_LOD1 / GLOBAL_Glass(_LOD1) MACO colour pass hashes (passes 0, 1, 3, 4, 5, 6);
# passes 2 (0xC41D2DA4 depth, GPCH 48 GPVD sem 0/9/12) and 7 (0x55B3FEFD shadow, GPCH 53 GPVD sem 0/9)
# accept stride-32 vehicle buffers natively and GPCH 48 already applies s12 crush morph.
# Only passes 0x57937537 and 0xAF357C52 are damaged passes (g_v4PerPanelData + broken-lamp decal active);
# the other 4 colour passes are undamaged (Driver.exe leaves g_v4PerPanelData zeroed on 0x008A8DA0 & 0x00594B93).
COLOUR_PASSES = frozenset({0x4E7019C2, 0x57937537, 0x529FB1C6, 0xAF357C52, 0x81A34B93, 0x7AB40164})
DAMAGED_COLOUR_PASSES = frozenset({0x57937537, 0xAF357C52})

# GPCI UIDs: {u32 hash, u32 100}
# LensMultiply & LensReflect stay at v2 (0xF024A011..0xF024A013); v4 introduces native
# Forza LampBacking (0xF024A036..0xF024A037), LampGlass (0xF024A038..0xF024A039), and
# uniform-slot unsplit LampCover (0xF024A034..0xF024A035), retiring v3 LampCover
# (0xF024A024..0xF024A025).
UID_LENS_MUL = struct.pack("<II", 0xF024A011, 100)
UID_LENS_REFL_FULL = struct.pack("<II", 0xF024A012, 100)
UID_LENS_REFL_LOD1 = struct.pack("<II", 0xF024A013, 100)
UID_LAMP_COVER_FULL_V2 = struct.pack("<II", 0xF024A014, 100)
UID_LAMP_COVER_LOD1_V2 = struct.pack("<II", 0xF024A015, 100)
UID_LAMP_COVER_FULL_V3 = struct.pack("<II", 0xF024A024, 100)
UID_LAMP_COVER_LOD1_V3 = struct.pack("<II", 0xF024A025, 100)
UID_LAMP_COVER_FULL = struct.pack("<II", 0xF024A034, 100)
UID_LAMP_COVER_LOD1 = struct.pack("<II", 0xF024A035, 100)
UID_LAMP_BACKING_FULL = struct.pack("<II", 0xF024A036, 100)
UID_LAMP_BACKING_LOD1 = struct.pack("<II", 0xF024A037, 100)
UID_LAMP_GLASS_FULL = struct.pack("<II", 0xF024A038, 100)
UID_LAMP_GLASS_LOD1 = struct.pack("<II", 0xF024A039, 100)

UID_EMISSIVE_REFL_FULL = struct.pack("<II", 0xF024A03A, 100)
UID_EMISSIVE_REFL_LOD1 = struct.pack("<II", 0xF024A03B, 100)
UID_FH4_BACKING_FULL = struct.pack("<II", 0xF024A03C, 100)
UID_FH4_BACKING_LOD1 = struct.pack("<II", 0xF024A03D, 100)

# Keep the disc programs and their package requirement independent of FH4.
SHADER_UIDS: dict[str, bytes] = {
    "FORZA_LensMultiply": UID_LENS_MUL,
    "FORZA_LensReflect_Full": UID_LENS_REFL_FULL,
    "FORZA_LensReflect_LOD1": UID_LENS_REFL_LOD1,
    "FORZA_LampCover_Full": UID_LAMP_COVER_FULL,
    "FORZA_LampCover_LOD1": UID_LAMP_COVER_LOD1,
    "FORZA_LampBacking_Full": UID_LAMP_BACKING_FULL,
    "FORZA_LampBacking_LOD1": UID_LAMP_BACKING_LOD1,
    "FORZA_LampGlass_Full": UID_LAMP_GLASS_FULL,
    "FORZA_LampGlass_LOD1": UID_LAMP_GLASS_LOD1,
}
LAMP_GPCH_UIDS = frozenset(SHADER_UIDS.values())
FH4_SHADERS = {
    "FORZA_EmissiveLensReflect_Full": UID_EMISSIVE_REFL_FULL,
    "FORZA_EmissiveLensReflect_LOD1": UID_EMISSIVE_REFL_LOD1,
    "FORZA_FH4LampBacking_Full": UID_FH4_BACKING_FULL,
    "FORZA_FH4LampBacking_LOD1": UID_FH4_BACKING_LOD1,
}
FH4_GPCH_UIDS = frozenset(FH4_SHADERS.values())
SHADER_UIDS.update(FH4_SHADERS)
SHADER_UIDS.update(decal_shaders.UIDS)
SHADER_UIDS.update(decal_shaders.TRIM_UIDS)
SHADER_UIDS.update(decal_shaders.EMBOSS_UIDS)
SHADER_UIDS.update(decal_shaders.MULTI_BASE_UIDS)
SHADER_UIDS.update(dash_shader.SHADERS)
SHADER_UIDS.update(wheel_shaders.UIDS)
ALL_GPCH_UIDS = frozenset(SHADER_UIDS.values())

# Retired GPCH UIDs (v1 0xF024A001..05, v2 LampCover 0xF024A014..15, v3 LampCover 0xF024A024..25);
# refused everywhere so stale builds cannot be packaged or installed.
RETIRED_GPCH_UIDS = frozenset(
    [
        *(struct.pack("<II", h, 100) for h in (0xF024A001, 0xF024A002, 0xF024A003, 0xF024A004, 0xF024A005)),
        UID_LAMP_COVER_FULL_V2,
        UID_LAMP_COVER_LOD1_V2,
        UID_LAMP_COVER_FULL_V3,
        UID_LAMP_COVER_LOD1_V3,
    ]
)

# MARP type-11 render-state enum indices (Driver.exe 0x00E985C4 & 0x00E98600).
RS_BLEND_ZERO = 0  # D3DBLEND_ZERO (1)
RS_BLEND_ONE = 1  # D3DBLEND_ONE (2)
RS_BLEND_SRCALPHA = 4  # D3DBLEND_SRCALPHA (5)
RS_BLEND_INVSRCALPHA = 5  # D3DBLEND_INVSRCALPHA (6)
RS_BLEND_DESTCOLOR = 6  # D3DBLEND_DESTCOLOR (9)
RS_BLENDOP_ADD = 0  # D3DBLENDOP_ADD (1)
RS_CULL_NONE = 0  # D3DCULL_NONE (1)
RS_CULL_CCW = 1  # D3DCULL_CCW (3)
RS_CULL_CW = 2  # D3DCULL_CW (2) - backface cull for DSF's CCW front-facing meshes

# Standard 5-element stride-32 GPVD matching vanilla Lights (GPCH 130) & Lights_LOD1 (GPCH 173, 0xa7ca67ec).
GPVD_STANDARD = struct.pack(
    "<I20I",
    5,
    0,
    4,
    1,
    0x1C27938A,  # POSITION:  short4  (pos / 4096)
    8,
    4,
    8,
    0xD1E1A9A5,  # TEXCOORD0: half4   (UV0.xy, UV1.zw)
    9,
    4,
    2,
    0x7C473A57,  # TEXCOORD1: ubyte4  (panel, damage, lightId+1, blur)
    5,
    4,
    6,
    0xC0384D2E,  # NORMAL:    ubyte4n (spherical intact.xy, damage delta.zw)
    12,
    4,
    8,
    0x90DEEC72,  # TEXCOORD4: half4   (vec3DamagePos in car metres)
)

# Material naming prefixes embedded in MATX (used by car_render & upvh lint).
MAT_PREFIX_MUL = "FORZA_LensMultiply_"
MAT_PREFIX_EMISSIVE_REFL = "FORZA_EmissiveLensReflect_"
MAT_PREFIX_FH4_BACKING = "FORZA_FH4LampBacking_"
MAT_PREFIX_REFL = "FORZA_LensReflect_"
MAT_PREFIX_COVER = "FORZA_LampCover_"
MAT_PREFIX_BACKING = "FORZA_LampBacking_"
MAT_PREFIX_LAMP_GLASS = "FORZA_LampGlass_"

# Section name patterns for exterior plain `glass` lamp covers.
LAMP_COVER_SEC_RE = re.compile(r"^(glass|lexan)[lr][ht]l", re.I)
LAMP_HOST_SEC_PREFIXES = ("bumper", "headlight", "taillight", "hood", "trunk")


# Standard IEEE 802.3 reflected CRC32 table (identical to Driver.exe 0x00E97C20).
def _build_crc_table() -> tuple[int, ...]:
    table: list[int] = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = ((c >> 1) ^ 0xEDB88320) if (c & 1) else (c >> 1)
        table.append(c ^ 0xD202EF8D)
    return tuple(table)


_CRC_TABLE = _build_crc_table()


def dsf_crc32(name: str) -> int:
    """Driver.exe 0x00BAA250 / 0x00BA6DE0: CRC32 with init 0xFFFFFFFF and no final XOR."""
    eax = 0xFFFFFFFF
    for b in name.encode("latin-1"):
        eax = (eax >> 8) ^ _CRC_TABLE[b ^ (eax & 0xFF)]
    return eax


# --- Xenos PWL -> D3D9 sRGB LUT (forza-lenses-re.md section 1 & 8) ------------


def _pwl_gamma_to_linear(byte_val: int) -> float:
    """Xbox 360 Xenos hardware PWLGammaToLinear (sign_xyz=3 on Forza Lights atlas)."""
    g = byte_val / 255.0
    if byte_val >= 192:
        scale, offset = 8.0 / 1024.0, -1024.0
    elif byte_val >= 96:
        scale, offset = 4.0 / 1024.0, -256.0
    elif byte_val >= 64:
        scale, offset = 2.0 / 1024.0, -64.0
    else:
        scale, offset = 1.0 / 1024.0, 0.0
    v = g * (255.0 * 1024.0 * scale) + offset
    v += math.trunc(v * scale)
    return max(0.0, min(1.0, v / 1023.0))


def _linear_to_srgb_byte(lin: float) -> int:
    """Inverse of D3D9 hardware D3DSAMP_SRGBTEXTURE decode -> 0..255 byte."""
    lin = max(0.0, min(1.0, lin))
    s = lin * 12.92 if lin <= 0.0031308 else 1.055 * (lin ** (1.0 / 2.4)) - 0.055
    return int(max(0, min(255, round(s * 255.0))))


PWL_TO_SRGB_LUT = np.array([_linear_to_srgb_byte(_pwl_gamma_to_linear(i)) for i in range(256)], dtype=np.uint8)


# --- Canonical HLSL sources ---------------------------------------------------

# Shared vehicle vertex unpacking (exact match to vanilla Lights_LOD1 GPCH 173, 0xa7ca67ec:
# g_v4PerPanelData[s9.y] crush morph of s12, s5.zw normal-delta rotation, g_v4LightColours[s9.z].w broken flag).
_COMMON_VS_DECL = """
float4 g_PanelTransforms[96];
float4 g_v4PerPanelData[64];
float4 g_v4LightColours[32];
float  g_fDamageEnabled = 0.0;
float4x4 g_mtxWorldRotationToScreen;
float4x4 g_ObjectToWorld;
float3 s_CamPos;
float4 g_vLightMapOffsetScale;
float4 s_FogParams;

struct VS_IN {
    float4 pos    : POSITION;
    float4 uv     : TEXCOORD0;
    float4 s9     : TEXCOORD1;
    float4 nrm    : NORMAL;
    float4 dmgPos : TEXCOORD4;
};

void unpackVehicleVert(
    VS_IN i,
    out float4 clipPos,
    out float3 worldPos,
    out float3 worldN,
    out float3 viewVec,
    out float fog,
    out float broken
) {
    // Exact DSF crush morph (GPCH 173 Vehicles_Functions.hlsl lines 505-559):
    // Driver.exe zeroes g_v4PerPanelData (0x00F40108) on undamaged cars (0x008A8DA0) and in the
    // frontend/garage (0x00594B93), and fills g_v4LightColours.w = 1.0 in the garage (0x00594BA7).
    // Vanilla Lights_LOD1 only enables crush/decal on damaged passes 0x57937537 and 0xAF357C52.
    // Gate by per-pass g_fDamageEnabled AND guard zero-filled untouched panel slots where
    // pData.w == 0 would otherwise evaluate fDamageOffset = -0.5.
    int dataIdx = (int)i.s9.y;
    float4 pData = g_v4PerPanelData[dataIdx];
    float panelActive = (pData.x != 0.0 || pData.w != 0.0) ? g_fDamageEnabled : 0.0;
    float iScratch = trunc(pData.w * 0.1);
    float fDamageOffset = (pData.w - 10.0 * iScratch) - 0.5;

    float3 p0 = i.pos.xyz * 0.000244140625;
    float fDamage = (pData.x - fDamageOffset * p0.x) * panelActive;
    float4 p = float4(p0 + fDamage * (i.dmgPos.xyz - p0), 1.0);

    int lightIdx = (int)i.s9.z;
    broken = g_fDamageEnabled * g_v4LightColours[lightIdx].w;

    int idx = (int)(i.s9.x * 3.0);
    float3 rotP;
    rotP.x = dot(g_PanelTransforms[idx + 0], p);
    rotP.y = dot(g_PanelTransforms[idx + 1], p);
    rotP.z = dot(g_PanelTransforms[idx + 2], p);

    clipPos = mul(float4(rotP, 1.0), g_mtxWorldRotationToScreen);

    float3 objPos = g_ObjectToWorld[3].xyz;
    worldPos = rotP + objPos;
    viewVec = s_CamPos - worldPos;

    // Exact DSF spherical normal unpack + damage normal-delta (GPCH 173 lines 567-577):
    // angles = nrm * 2pi - pi; phi_theta = angles.xy + fDamage * angles.zw
    float4 angles = i.nrm * 6.28318548 - 3.14159274;
    float2 ang = angles.xy + fDamage * angles.zw;
    float sT, cT, sP, cP;
    sincos(ang.y, sT, cT);
    sincos(ang.x, sP, cP);
    float3 nObj = float3(sT * sP, cP, cT * sP);
    worldN.x = dot(g_PanelTransforms[idx + 0].xyz, nObj);
    worldN.y = dot(g_PanelTransforms[idx + 1].xyz, nObj);
    worldN.z = dot(g_PanelTransforms[idx + 2].xyz, nObj);

    float fd = saturate(clipPos.w * s_FogParams.x - s_FogParams.y);
    fog = saturate(fd * s_FogParams.z);
}
"""

FX_LENS_MULTIPLY = (
    _COMMON_VS_DECL
    + """
float4 g_v4LensFilterScale = float4(1, 1, 1, 0);
float4 g_v4LensFilterBias  = float4(0, 0, 0, 0);
texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state { Texture = <g_texDiffuseMap>; };
texture g_texDecalNormalMap;
sampler2D g_samDecalNormalMap = sampler_state { Texture = <g_texDecalNormalMap>; };

struct VS_OUT {
    float4 pos       : POSITION;
    float4 uv        : TEXCOORD0;
    float2 fogBroken : TEXCOORD1;
};

VS_OUT mainVS(VS_IN i) {
    VS_OUT o;
    float3 wp, wn, vv;
    float fg, brk;
    unpackVehicleVert(i, o.pos, wp, wn, vv, fg, brk);
    o.uv = i.uv;
    o.fogBroken = float2(fg, brk);
    return o;
}

float4 mainPS(VS_OUT i) : COLOR0 {
    float3 L = tex2D(g_samDiffuseMap, i.uv.xy).rgb;
    // Vanilla Lights_LOD1 GPCH 173 broken-lamp mask (Vehicles_Functions.hlsl lines 160-166):
    // sample g_samDecalNormalMap(UV1).a unconditionally (mip-safe), apply when broken > 0.005.
    float rawDecalA = tex2D(g_samDecalNormalMap, i.uv.zw).a;
    float decalA = (i.fogBroken.y > 0.005) ? rawDecalA : 1.0;
    // Forza detail_glass_clear/_amber: L + GlassColor_lin
    // Forza detail_glass_red:          (DarkValues + (LightValues - DarkValues)*L.r, L.g, L.b)
    // Lower clamp at 0.0 matches Xbox 360 EDRAM 7e3 unsigned-float RT; no upper clamp
    // (Forza LightValues > 1.0, e.g. BMW_M6_13 3.999998, passes verbatim).
    float3 flt = max(L * g_v4LensFilterScale.rgb + g_v4LensFilterBias.rgb, 0.0);
    // When broken > 0.005, missing glass (decalA -> 0) stops filtering (flt -> 1.0) so the
    // backing Lights mesh's single decal.a darkening shows cleanly without double attenuation.
    flt = lerp(float3(1.0, 1.0, 1.0), flt, decalA);
    // Fade filter toward identity (1.0) in distance fog so fogged surfaces don't darken
    flt = lerp(flt, float3(1.0, 1.0, 1.0), i.fogBroken.x);
    return float4(flt, 1.0);
}

technique Tech {
    pass P0 {
        VertexShader = compile vs_3_0 mainVS();
        PixelShader  = compile ps_3_0 mainPS();
    }
}
"""
)


def _env_snippets(*, lod1: bool) -> tuple[str, str, str, str]:
    if lod1:
        return (
            """
float4x4 g_WorldToCam;
float4 g_vec4ViewportBoundaries = float4(0, 0, 1, 1);
texture g_texSphericalEnvMap;
sampler2D g_samSphericalEnvMap = sampler_state { Texture = <g_texSphericalEnvMap>; };
""",
            """
    float4 vCam : TEXCOORD7;
    float4 nCam : TEXCOORD8;
""",
            """
    o.vCam = float4(mul(vv, (float3x3)g_WorldToCam), 0.0);
    o.nCam = float4(mul(wn, (float3x3)g_WorldToCam), saturate(g_WorldToCam[1].z) * 0.5);
""",
            """
    float3 nc = normalize(i.nCam.xyz);
    float3 vc = normalize(i.vCam.xyz);
    float3 rc = reflect(-vc, nc);
    float2 euv = rc.xy * 0.5 + 0.5;
    euv.y = (1.0 - euv.y) - i.nCam.w;
    euv = euv * g_vec4ViewportBoundaries.zw + g_vec4ViewportBoundaries.xy;
    float3 env = tex2D(g_samSphericalEnvMap, euv).rgb * g_hCubemapLuminanceBoost;
""",
        )
    return (
        """
texture g_texCubeMap;
samplerCUBE g_samCubeMap = sampler_state { Texture = <g_texCubeMap>; };
""",
        """
    float3 refl : TEXCOORD8;
""",
        """
    o.refl = reflect(-vv, wn);
""",
        """
    float3 env = texCUBE(g_samCubeMap, i.refl).rgb * g_hCubemapLuminanceBoost;
""",
    )


_GLOW = """    float3 glowCol;
    if (runLvl > 0.0) {
        float run_t = saturate(lvl / runLvl);
        float brk_t = saturate((lvl - runLvl) / max(1.0 - runLvl, 1e-4));
        glowCol = lerp(g_v4GlowRunColor.rgb, g_v4GlowColor.rgb, brk_t) * run_t;
    } else {
        glowCol = g_v4GlowColor.rgb * lvl;
    }
"""

# FH4 CarLightScenario.pc.pso, lighting_ch1normlite_ch1mask lines 1228-1235.
# DXBC exp and SM3 exp2 both take a base-2 exponent.
_FH4_UNLIT = """
    float isMetal = g_v4FH4Backing.x;
    float gloss = g_v4FH4Backing.y;
    float4 r = gloss * float4(1.04166663, 0.475, 0.018229166, 0.25) + float4(0, 0, -0.015625, 0.75);
    float t = r.x * min(exp2(-9.28 * ndv), r.y) + r.z;
    float3 F0 = lerp(float3(0.04, 0.04, 0.04), tex.rgb, isMetal);
    float3 ibl = saturate(F0 * (r.w - t) + t);
    float3 unlit = (1.0 - isMetal) * tex.rgb * (dir + amb) + ibl * envLit;
"""

_LENS_GLOW_DECL = """
float4 g_v4GlowColor;
float4 g_v4GlowRunColor;
texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state { Texture = <g_texDiffuseMap>; };
"""
_LENS_GLOW = (
    """
    float3 lc = max(i.light, 0.0);
    float lvl = saturate(max(lc.r, max(lc.g, lc.b)) * g_v4GlowColor.w);
    float runLvl = g_v4GlowRunColor.w;
"""
    + _GLOW
    + """
    refl += cov * glowCol * decalA;
"""
)


def _make_lens_reflect_fx(*, lod1: bool, emissive: bool = False) -> str:
    env_decl, vs_out_extra, vs_compute_extra, ps_env_sample = _env_snippets(lod1=lod1)
    return (
        _COMMON_VS_DECL
        + env_decl
        + f"""
{_LENS_GLOW_DECL if emissive else ""}float4 g_v4LensFresnel = float4(0.1, 0.4, 1.0, 5.0); // (Direct, Glancing, FresnelScale, FresnelPower)
float  g_fLensFresnelBiasA = 0.0;
float  g_hCubemapLuminanceBoost = 1.0;
float4 g_vecShadowModifier = float4(0.5, 0.5, 0.0, 0.0);
texture g_texLightMap;
sampler2D g_samLightMap = sampler_state {{ Texture = <g_texLightMap>; }};
texture g_texDecalNormalMap;
sampler2D g_samDecalNormalMap = sampler_state {{ Texture = <g_texDecalNormalMap>; }};

struct VS_OUT {{
    float4 pos       : POSITION;
    float3 nrm       : TEXCOORD1;
    float4 viewF     : TEXCOORD2;
    float3 uv1Broken : TEXCOORD3;
    float2 lmUV      : TEXCOORD6;
{"    float2 uv : TEXCOORD0; float3 light : TEXCOORD4;" if emissive else ""}{vs_out_extra}
}};

VS_OUT mainVS(VS_IN i) {{
    VS_OUT o;
    float3 wp, wn, vv;
    float fg, brk;
    unpackVehicleVert(i, o.pos, wp, wn, vv, fg, brk);
    o.nrm = wn;
    o.viewF = float4(vv, fg);
    o.uv1Broken = float3(i.uv.zw, brk);
    o.lmUV = wp.xz * g_vLightMapOffsetScale.xy + g_vLightMapOffsetScale.zw;
{"    o.uv = i.uv.xy; o.light = g_v4LightColours[(int)i.s9.z].rgb;" if emissive else ""}{vs_compute_extra}
    return o;
}}

float4 mainPS(VS_OUT i) : COLOR0 {{
    float3 N = normalize(i.nrm);
    float3 V = normalize(i.viewF.xyz);
    float ndv = saturate(dot(N, V));

    float2 lm = tex2D(g_samLightMap, i.lmUV).xy;
    float ambAmt = lm.x * 0.4 + 0.6;
    float dirAmt = saturate(lm.y * 2.0);
    float shadowMod = dirAmt * g_vecShadowModifier.x + ambAmt * g_vecShadowModifier.y + g_vecShadowModifier.z;

    float rawDecalA = tex2D(g_samDecalNormalMap, i.uv1Broken.xy).a;
    float decalA = (i.uv1Broken.z > 0.005) ? rawDecalA : 1.0;

    // Forza detail_glass_* pass 1 Fresnel clearcoat (shaders_v16.fxobj PS microcode,
    // tools/re/forza_lens.py:390): writes E^2 * k without sqrt() into Forza's sqrt(linear) RT,
    // so linear energy (at B=0) is (E^2 * k)^2. Clamp DSF's HDR spherical envmap (T#6) to LDR
    // [0, 1] matching Forza's LDR E^2 and vanilla DSF vehicle shaders' sat() reflection clamp;
    // Forza uses reflectionScaler = 1.0 (forza-lenses-re.md §7), not DSF's g_fTexMul2.z (3.0).
    // k = max(lerp(Glancing, Direct, f), 0.0) matches Xbox 360 EDRAM 7e3 unsigned-float RT.
    float p = (ndv > 0.0) ? pow(ndv, g_v4LensFresnel.w) : ((g_v4LensFresnel.w == 0.0) ? 1.0 : 0.0);
    float f = g_v4LensFresnel.z * p + g_fLensFresnelBiasA;
    float k = max(lerp(g_v4LensFresnel.y, g_v4LensFresnel.x, f), 0.0);
{ps_env_sample}
    float3 envLdr = saturate(env);
    float3 reflTerm = envLdr * k;
{"    float cov = tex2D(g_samDiffuseMap, i.uv).a;\n    float3 refl = (reflTerm * reflTerm) * shadowMod * decalA * ((g_v4GlowColor.w < 0.0) ? cov : 1.0);" if emissive else "    float3 refl = (reflTerm * reflTerm) * shadowMod * decalA;"}

{_LENS_GLOW if emissive else ""}    // Additive pass: attenuate by (1 - fog) instead of adding fog colour
    float3 outRgb = max(refl * (1.0 - i.viewF.w), 0.0);
    return float4(outRgb, 0.0);
}}

technique Tech {{
    pass P0 {{
        VertexShader = compile vs_3_0 mainVS();
        PixelShader  = compile ps_3_0 mainPS();
    }}
}}
"""
    )


def _make_lamp_cover_fx(*, lod1: bool) -> str:
    env_decl, vs_out_extra, vs_compute_extra, ps_env_sample = _env_snippets(lod1=lod1)
    return (
        _COMMON_VS_DECL
        + env_decl
        + f"""
// Forza glass / lights_glass v4 parameters (shaders_v16.fxobj PS microcode):
// g_v4CoverGlassColor = (GlassColor_lin.rgb, GlassColor.w)
// g_v4CoverParams     = (PaintScale, GlassMaxOpacity, F0, FresnelScalar)
// g_v4CoverFlags      = (isTextured [0=plain glass, 1=lights_glass], envDampner, 0, 0)
// g_v4CoverSpecColor  = (SpecularColor_lin.rgb, 0)
// g_v4CoverEmitParams = (enabled [0/1], 0, 0, 0)
// g_v4CoverEmitUv     = (scaleX, scaleY, biasX, biasY) mapping car-local rest p0.xy -> [0,1]^2 emit map
// g_v4CoverSlotL/R    = (slot0, slot1, slot2, slot3) uniform g_v4LightColours indices for L (p0.x>=0) / R (p0.x<0)
// g_v4CoverInvScale   = (invScale0..3) exact Driver.exe 0x008A78E0 slot normalizers -> lvl in [0, 1]
// g_v4CoverCol0..3    = per-channel Forza linear HDR emission RGB (ch0=A, ch1=R, ch2=G, ch3=B)
// g_v4CoverCol0Run    = (runColor0.rgb, runLvl0 [0=single-state, >0=two-state threshold])
float4 g_v4CoverGlassColor = float4(0.01, 0.01, 0.01, 0.3);
float4 g_v4CoverParams     = float4(1.0, 1.0, 0.3141, 0.6);
float4 g_v4CoverFlags      = float4(0.0, 0.3, 0.0, 0.0);
float4 g_v4CoverSpecColor  = float4(1.0, 1.0, 1.0, 0.0);
float4 g_v4CoverEmitParams = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverEmitUv     = float4(1.0, 1.0, 0.0, 0.0);
float4 g_v4CoverSlotL      = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverSlotR      = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverInvScale   = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverCol0       = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverCol0Run    = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverCol1       = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverCol2       = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4CoverCol3       = float4(0.0, 0.0, 0.0, 0.0);

float4 s_LightDirectionalColour;
float4 s_LightDirectionalDirection;
float4 s_LightSpecularColour;
float4 s_LightSpecularDirection;
float4 g_LightAmbVariationDirection;
float4 g_LightAmbVariationColBoundLower;
float4 g_LightAmbVariationColBoundUpper;
float4 s_FogColour;
float4 g_vec4FinalTintColour = float4(1, 1, 1, 0);
float4 g_vecShadowModifier = float4(0.5, 0.5, 0.0, 0.0);
float  g_hCubemapLuminanceBoost = 1.0;
float  g_hSpecularPower = 50.0;
float  g_hSpecularIntensity = 0.0;

texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state {{ Texture = <g_texDiffuseMap>; }};
texture g_texCoverEmitMap;
sampler2D g_samCoverEmitMap = sampler_state {{ Texture = <g_texCoverEmitMap>; }};
texture g_texLightMap;
sampler2D g_samLightMap = sampler_state {{ Texture = <g_texLightMap>; }};
texture g_texDecalNormalMap;
sampler2D g_samDecalNormalMap = sampler_state {{ Texture = <g_texDecalNormalMap>; }};

float fetchSlotLvl(float slotF, float invScale) {{
    int idx = (int)(slotF + 0.5);
    float3 lc = (idx > 0) ? max(g_v4LightColours[idx].rgb, 0.0) : float3(0.0, 0.0, 0.0);
    return saturate(max(lc.r, max(lc.g, lc.b)) * invScale);
}}

struct VS_OUT {{
    float4 pos    : POSITION;
    float4 uv     : TEXCOORD0;
    float4 nrmB   : TEXCOORD1;
    float4 viewF  : TEXCOORD2;
    float4 chLvlL : TEXCOORD3;
    float4 chLvlR : TEXCOORD4;
    float4 emUV   : TEXCOORD5;
    float2 lmUV   : TEXCOORD6;
{vs_out_extra}
}};

VS_OUT mainVS(VS_IN i) {{
    VS_OUT o;
    float3 wp, wn, vv;
    float fg, brk;
    unpackVehicleVert(i, o.pos, wp, wn, vv, fg, brk);
    float3 p0 = i.pos.xyz * 0.000244140625;
    o.uv = i.uv;
    o.nrmB = float4(wn, brk);
    o.viewF = float4(vv, fg);
    // Uniform light-slot levels fetched from MARP slot constants (NEVER i.s9.z).
    o.chLvlL = float4(
        fetchSlotLvl(g_v4CoverSlotL.x, g_v4CoverInvScale.x),
        fetchSlotLvl(g_v4CoverSlotL.y, g_v4CoverInvScale.y),
        fetchSlotLvl(g_v4CoverSlotL.z, g_v4CoverInvScale.z),
        fetchSlotLvl(g_v4CoverSlotL.w, g_v4CoverInvScale.w)
    );
    o.chLvlR = float4(
        fetchSlotLvl(g_v4CoverSlotR.x, g_v4CoverInvScale.x),
        fetchSlotLvl(g_v4CoverSlotR.y, g_v4CoverInvScale.y),
        fetchSlotLvl(g_v4CoverSlotR.z, g_v4CoverInvScale.z),
        fetchSlotLvl(g_v4CoverSlotR.w, g_v4CoverInvScale.w)
    );
    o.emUV = float4(p0.xy * g_v4CoverEmitUv.xy + g_v4CoverEmitUv.zw, g_v4CoverEmitParams.x, p0.x);
    o.lmUV = wp.xz * g_vLightMapOffsetScale.xy + g_vLightMapOffsetScale.zw;
{vs_compute_extra}
    return o;
}}

float4 mainPS(VS_OUT i) : COLOR0 {{
    float3 N = normalize(i.nrmB.xyz);
    float3 V = normalize(i.viewF.xyz);
    float ndv = saturate(dot(N, V));

    float2 lm = tex2D(g_samLightMap, i.lmUV).xy;
    float ambAmt = lm.x * 0.4 + 0.6;
    float dirAmt = saturate(lm.y * 2.0);
    float shadowMod = dirAmt * g_vecShadowModifier.x + ambAmt * g_vecShadowModifier.y + g_vecShadowModifier.z;

    float4 tex = tex2D(g_samDiffuseMap, i.uv.xy);
    float rawDecalA = tex2D(g_samDecalNormalMap, i.uv.zw).a;
    float decalA = (i.nrmB.w > 0.005) ? rawDecalA : 1.0;
    float isTex = g_v4CoverFlags.x;

    float F0 = g_v4CoverParams.z;
    float F  = F0 + (1.0 - F0) * pow(1.0 - ndv, 5.0);
    float Fr_raw = g_v4CoverParams.w * F;
    float Fr = saturate(Fr_raw);

    float hl = saturate(0.5 * dot(N, -s_LightDirectionalDirection.xyz) + 0.5);
    hl = hl * hl;
    float3 dir = hl * s_LightDirectionalColour.rgb * dirAmt;

    float3 Rl = reflect(s_LightSpecularDirection.xyz, N);
    float rdl = saturate(dot(Rl, V));
    float spPow = (rdl > 0.0) ? pow(rdl, g_hSpecularPower) : ((g_hSpecularPower == 0.0) ? 1.0 : 0.0);
    float sp = spPow * g_hSpecularIntensity * dirAmt;
{ps_env_sample}
    float3 envLit = saturate(env) * lerp(1.0, shadowMod, g_v4CoverFlags.y);

    float3 plainBase = g_v4CoverGlassColor.rgb * (0.4 + 0.6 * hl)
                     + sp * g_v4CoverSpecColor.rgb * s_LightSpecularColour.rgb;
    float3 texBase = tex.rgb * g_v4CoverParams.x * g_v4CoverGlassColor.rgb * dir;
    float3 litBase = lerp(plainBase, texBase, isTex);
    float3 envTerm = lerp(envLit, envLit * tex.rgb, isTex);
    float3 coverRgb = lerp(litBase, envTerm, Fr);

    // Premultiplied alpha (ONE, INVSRCALPHA): A_out = a*(2-a), so hardware computes
    // (1 - a)^2 * (B_base + B_emit) directly from FORZA_LampBacking's unclamped HDR RT.
    // Add only the Forza sqrt-RT cross-term 2*a*(1 - a)*sqrt(max(coverRgb, 0) * B_emit)
    // from the 4-channel uniform-slot emit map (A=ch0, R=ch1, G=ch2, B=ch3).
    float a = min(max(max(tex.a * isTex, g_v4CoverGlassColor.w) + sp + Fr_raw, 0.0), g_v4CoverParams.y);
    a *= decalA;
    float a_lin = saturate(a * (2.0 - a));
    float3 premulRgb = (a * a) * coverRgb;

    float4 em = tex2D(g_samCoverEmitMap, i.emUV.xy);
    float4 emMask = (em * em) * step(0.5, i.emUV.z);
    float4 lvl = (i.emUV.w >= 0.0) ? i.chLvlL : i.chLvlR;
    float runLvl0 = g_v4CoverCol0Run.w;
    float3 col0;
    if (runLvl0 > 0.0) {{
        float run_t = saturate(lvl.x / runLvl0);
        float brk_t = saturate((lvl.x - runLvl0) / max(1.0 - runLvl0, 1e-4));
        col0 = lerp(g_v4CoverCol0Run.rgb, g_v4CoverCol0.rgb, brk_t) * run_t;
    }} else {{
        col0 = g_v4CoverCol0.rgb * lvl.x;
    }}
    float3 bEmit = emMask.a * col0
                 + emMask.r * (g_v4CoverCol1.rgb * lvl.y)
                 + emMask.g * (g_v4CoverCol2.rgb * lvl.z)
                 + emMask.b * (g_v4CoverCol3.rgb * lvl.w);
    float oneMinusA = 1.0 - a;
    premulRgb += (2.0 * a * oneMinusA) * sqrt(max(coverRgb, 0.0) * max(bEmit, 0.0));

    float3 outRgb = lerp(premulRgb, a_lin * s_FogColour.rgb, i.viewF.w);
    outRgb = lerp(outRgb, a_lin * g_vec4FinalTintColour.rgb, g_vec4FinalTintColour.a);
    return float4(clamp(outRgb, 0.0, 1024.0), a_lin);
}}

technique Tech {{
    pass P0 {{
        VertexShader = compile vs_3_0 mainVS();
        PixelShader  = compile ps_3_0 mainPS();
    }}
}}
"""
    )


def _make_lamp_backing_fx(*, lod1: bool, translucent: bool = False, fh4: bool = False) -> str:
    env_decl, vs_out_extra, vs_compute_extra, ps_env_sample = _env_snippets(lod1=lod1)
    glass_decl = (
        "float4 g_v4GlassAlpha     = float4(1.0, 1.0, 0.0, 0.0); // (GlassColor.w, GlassMaxOpacity, 0, 0)\n"
        if translucent
        else ""
    )
    if translucent:
        lm_field = "    float2 lmUV    : TEXCOORD6;"
        lm_vs = "    o.lmUV = wp.xz * g_vLightMapOffsetScale.xy + g_vLightMapOffsetScale.zw;"
        lm_ps = "    float2 lm = tex2D(g_samLightMap, i.lmUV).xy;"
        output_block = """
    // Forza translucent lights_gls_* (constant GlassMaxOpacity) / translucent reflector
    // (min(max(max(tex.a, GlassColor.w) + Fr_raw, 0), GlassMaxOpacity)) in sqrt-blend space:
    float aRefl = min(max(max(tex.a, g_v4GlassAlpha.x) + Fr_raw, 0.0), g_v4GlassAlpha.y);
    float a = lerp(aRefl, g_v4GlassAlpha.y, isLampGlass);
    a *= decalA;
    float a_lin = saturate(a * (2.0 - a));
    float3 premulRgb = (a * a) * (unlit + emission);
    float3 outRgb = lerp(premulRgb, a_lin * s_FogColour.rgb, i.viewF.w);
    outRgb = lerp(outRgb, a_lin * g_vec4FinalTintColour.rgb, g_vec4FinalTintColour.a);
    return float4(clamp(outRgb, 0.0, 1024.0), a_lin);
"""
    else:
        lm_field = "    float4 lmZw    : TEXCOORD6;"
        lm_vs = "    o.lmZw = float4(wp.xz * g_vLightMapOffsetScale.xy + g_vLightMapOffsetScale.zw, o.pos.zw);"
        lm_ps = "    float2 lm = tex2D(g_samLightMap, i.lmZw.xy).xy;"
        output_block = """
    float3 col = (unlit + emission) * decalA;
    col = lerp(col, s_FogColour.rgb, i.viewF.w);
    col = lerp(col, g_vec4FinalTintColour.rgb, g_vec4FinalTintColour.a);
    // Clamp RGB to Xbox 360 EDRAM 7e3 linear range [0, 1024] (32^2) so unclamped HDR survives
    // cleanly into FORZA_LensMultiply and FORZA_LampCover without NaN/Inf.
    // Encode inverted NDC depth (1 - z/w) into T#3.a matching vanilla GPCH 130/155/161/173
    // (GeneralFunctions.hlsl:352) so Pass 0x51 soft particles (basicParticles.fx DecodeDepthPC)
    // depth-test wheel smoke against the lamp surface instead of reading 1.0 (near clip plane).
    return float4(clamp(col, 0.0, 1024.0), 1.0 - i.lmZw.z / i.lmZw.w);
"""
    disc_params = (
        ""
        if fh4
        else """    float3 gc = g_v4BackingGlass.rgb;
    float paintScale = g_v4BackingGlass.w;
    float3 ambC = g_v4BackingAmbient.rgb;
    float cubeScale = g_v4BackingAmbient.w;
    float isLampGlass = g_v4BackingFresnel.w;
    float isFm4 = g_v4BackingFlags.x;

    float F0 = g_v4BackingFresnel.x;
    float F  = F0 + (1.0 - F0) * pow(1.0 - ndv, 5.0);
    float Fr_raw = g_v4BackingFresnel.y * F;
    float Fr = saturate(Fr_raw);

"""
    )
    unlit = (
        _FH4_UNLIT
        if fh4
        else """    // Forza white_brake (shaders_v16.fxobj FH1 & FM4 p0): no additive emission; swaps
    // diffuse tint to WhiteBrakeColor when braking (cndgt c58.x, WhiteBrakeColor, 1).
    float brakeOn = (runLvl > 0.0) ? step(runLvl + 0.005, lvl) : step(0.005, lvl);
    float3 brakeTint = (maskMode > 2.5 && brakeOn > 0.5) ? g_v4GlowColor.rgb : float3(1.0, 1.0, 1.0);

    float3 dirTerm = gc * paintScale * dir;
    float3 glsUnlit = tex.rgb * (gc * ambC * amb + lerp(dirTerm, envLit, Fr));
    float3 fm4Unlit = ambC * amb + tex.rgb * (dirTerm * brakeTint + cubeScale * envLit);
    float3 fh1Unlit = tex.rgb * (gc * brakeTint * (paintScale * dir + ambC * amb) + cubeScale * envLit);
    float3 lampUnlit = lerp(fh1Unlit, fm4Unlit, isFm4);
    float3 unlit = lerp(lampUnlit, glsUnlit, isLampGlass);

"""
    )
    if fh4:
        glass_decl = "float4 g_v4FH4Backing; // (IsMetal, gloss, 0, 0)"
    return (
        _COMMON_VS_DECL
        + env_decl
        + f"""
// Decoded Forza lamp / reflector / lights_gls_* shader parameters (shaders_v16.fxobj):
// g_v4BackingGlass   = (GlassColor_lin.rgb, PaintScale)
// g_v4BackingAmbient = (AmbientColor_lin.rgb, CubeScale)   [AmbientColor=0 when shZero]
// g_v4BackingFresnel = (F0, FresnelScalar, EnvDampner, isLampGlass [0=lamp/refl, 1=lights_gls_*])
// g_v4BackingFlags   = (isFm4 [0=FH1, 1=FM4], maskMode [0=tex.a, 1=tex.rgb, 2=1.0], invSlotScale, 0)
// g_v4GlowColor      = (Forza full-state linear RGB, 0)
// g_v4GlowRunColor   = (Forza running-state linear RGB, runLvl [0=single-state, >0=two-state threshold])
float4 g_v4BackingGlass   = float4(1.0, 1.0, 1.0, 0.3);
float4 g_v4BackingAmbient = float4(0.1, 0.1, 0.1, 0.9);
float4 g_v4BackingFresnel = float4(0.06, 1.0, 0.3, 0.0);
float4 g_v4BackingFlags   = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4GlowColor      = float4(0.0, 0.0, 0.0, 0.0);
float4 g_v4GlowRunColor   = float4(0.0, 0.0, 0.0, 0.0);
{glass_decl}
float4 s_LightDirectionalColour;
float4 s_LightDirectionalDirection;
float4 g_LightAmbVariationDirection;
float4 g_LightAmbVariationColBoundLower;
float4 g_LightAmbVariationColBoundUpper;
float4 s_FogColour;
float4 g_vec4FinalTintColour = float4(1, 1, 1, 0);
float4 g_vecShadowModifier = float4(0.5, 0.5, 0.0, 0.0);
float  g_hCubemapLuminanceBoost = 1.0;

texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state {{ Texture = <g_texDiffuseMap>; }};
texture g_texLightMap;
sampler2D g_samLightMap = sampler_state {{ Texture = <g_texLightMap>; }};
texture g_texDecalNormalMap;
sampler2D g_samDecalNormalMap = sampler_state {{ Texture = <g_texDecalNormalMap>; }};

struct VS_OUT {{
    float4 pos     : POSITION;
    float4 uv      : TEXCOORD0;
    float4 nrmB    : TEXCOORD1;
    float4 viewF   : TEXCOORD2;
    float4 lightAo : TEXCOORD3;
{lm_field}
{vs_out_extra}
}};

VS_OUT mainVS(VS_IN i) {{
    VS_OUT o;
    float3 wp, wn, vv;
    float fg, brk;
    unpackVehicleVert(i, o.pos, wp, wn, vv, fg, brk);
    o.uv = i.uv;
    o.nrmB = float4(wn, brk);
    o.viewF = float4(vv, fg);
    o.lightAo = float4(g_v4LightColours[(int)i.s9.z].rgb, i.pos.w * 0.000244140625);
{lm_vs}
{vs_compute_extra}
    return o;
}}

float4 mainPS(VS_OUT i) : COLOR0 {{
    float3 N = normalize(i.nrmB.xyz);
    float3 V = normalize(i.viewF.xyz);
    float ndv = saturate(dot(N, V));

{lm_ps}
    float ambAmt = lm.x * 0.4 + 0.6;
    float dirAmt = saturate(lm.y * 2.0);
    float shadowMod = dirAmt * g_vecShadowModifier.x + ambAmt * g_vecShadowModifier.y + g_vecShadowModifier.z;

    float4 tex = tex2D(g_samDiffuseMap, i.uv.xy);
    float rawDecalA = tex2D(g_samDecalNormalMap, i.uv.zw).a;
    float decalA = (i.nrmB.w > 0.005) ? rawDecalA : 1.0;

    float ao = saturate(i.lightAo.w);
    float3 ambCol = g_LightAmbVariationColBoundUpper.rgb
                  - dot(N, g_LightAmbVariationDirection.xyz) * g_LightAmbVariationColBoundLower.rgb;
    float3 amb = ambAmt * ao * ambCol;

    float hl = saturate(0.5 * dot(N, -s_LightDirectionalDirection.xyz) + 0.5);
    hl = hl * hl;
    float3 dir = hl * s_LightDirectionalColour.rgb * dirAmt * (1.0 + 0.66 * (ao - 1.0));
{ps_env_sample}
    float3 envLit = saturate(env) * lerp(1.0, shadowMod, g_v4BackingFresnel.z);

{disc_params}    float3 lc = max(i.lightAo.xyz, 0.0);
    float lvl = saturate(max(lc.r, max(lc.g, lc.b)) * g_v4BackingFlags.z);
    float runLvl = g_v4GlowRunColor.w;
    float maskMode = g_v4BackingFlags.y;
{unlit}{_GLOW}    float3 mask = (maskMode > 2.5) ? float3(0.0, 0.0, 0.0)
                : ((maskMode > 1.5) ? float3(1.0, 1.0, 1.0)
                : ((maskMode > 0.5) ? tex.rgb : tex.aaa));
    float3 emission = mask * glowCol;
{output_block}
}}

technique Tech {{
    pass P0 {{
        VertexShader = compile vs_3_0 mainVS();
        PixelShader  = compile ps_3_0 mainPS();
    }}
}}
"""
    )


HLSL_SOURCES: dict[str, str] = {
    "FORZA_LensMultiply": FX_LENS_MULTIPLY,
    "FORZA_LensReflect_Full": _make_lens_reflect_fx(lod1=False),
    "FORZA_LensReflect_LOD1": _make_lens_reflect_fx(lod1=True),
    "FORZA_LampCover_Full": _make_lamp_cover_fx(lod1=False),
    "FORZA_LampCover_LOD1": _make_lamp_cover_fx(lod1=True),
    "FORZA_LampBacking_Full": _make_lamp_backing_fx(lod1=False, translucent=False),
    "FORZA_LampBacking_LOD1": _make_lamp_backing_fx(lod1=True, translucent=False),
    "FORZA_LampGlass_Full": _make_lamp_backing_fx(lod1=False, translucent=True),
    "FORZA_LampGlass_LOD1": _make_lamp_backing_fx(lod1=True, translucent=True),
    "FORZA_EmissiveLensReflect_Full": _make_lens_reflect_fx(lod1=False, emissive=True),
    "FORZA_EmissiveLensReflect_LOD1": _make_lens_reflect_fx(lod1=True, emissive=True),
    "FORZA_FH4LampBacking_Full": _make_lamp_backing_fx(lod1=False, fh4=True),
    "FORZA_FH4LampBacking_LOD1": _make_lamp_backing_fx(lod1=True, fh4=True),
    **decal_shaders.sources(_env_snippets),
    **wheel_shaders.sources(_env_snippets),
    dash_shader.NAME: dash_shader.source(dash_shader.SIZE),
    dash_shader.HD_NAME: dash_shader.source(dash_shader.HD_SIZE),
    dash_shader.WIPE_NAME: dash_shader.source(dash_shader.SIZE, wipe=True),
    dash_shader.WIPE_HD_NAME: dash_shader.source(dash_shader.HD_SIZE, wipe=True),
}


def hlsl_sha256(name: str) -> str:
    return hashlib.sha256(HLSL_SOURCES[name].encode("utf-8")).hexdigest()


# --- Material parameter specs parsed from Forza ShaderSettings.xml ------------


def _srgb_to_lin_scalar(c: float) -> float:
    a = abs(c)
    lin = a / 12.92 if a <= 0.04045 else ((a + 0.055) / 1.055) ** 2.4
    return math.copysign(lin, c)


def _srgb_to_lin_rgb(rgb: tuple[float, ...]) -> tuple[float, float, float]:
    return (_srgb_to_lin_scalar(float(rgb[0])), _srgb_to_lin_scalar(float(rgb[1])), _srgb_to_lin_scalar(float(rgb[2])))


def _fresnel_f0(ior: float) -> float:
    r = (ior - 1.0) / (ior + 1.0)
    return r * r


parse_lamp_settings = fm.parse_lamp_settings


@dataclass(frozen=True)
class LensMulSpec:
    """Parameters for a twin FORZA_LensMultiply + FORZA_LensReflect material pair."""

    scale: tuple[float, float, float]
    bias: tuple[float, float, float]
    direct: float
    glancing: float
    fresnel_scale: float
    fresnel_power: float
    fresnel_bias_a: float


@dataclass(frozen=True)
class CoverSpec:
    """Parameters for a FORZA_LampCover material (plain glass or lights_glass)."""

    is_textured: bool
    glass_rgb_lin: tuple[float, float, float]
    glass_w: float
    paint_scale: float
    max_opacity: float
    f0: float
    fresnel_scalar: float
    spec_power: float
    spec_amount: float
    spec_rgb_lin: tuple[float, float, float] = (1.0, 1.0, 1.0)
    env_dampner: float = 0.0
    is_rear: bool = False
    behind_lens: bool = False


@dataclass(frozen=True)
class BackingSpec:
    """Parameters for a FORZA_LampBacking (opaque) or FORZA_LampGlass (translucent) material."""

    glass_rgb_lin: tuple[float, float, float]
    paint_scale: float
    ambient_rgb_lin: tuple[float, float, float]
    cube_scale: float
    f0: float
    fresnel_scalar: float
    env_dampner: float
    is_lamp_glass: bool
    is_fm4: bool
    mask_mode: int  # 0=FH1 tex.a, 1=FM4 tex.rgb, 2=uniform 1.0, 3=Forza white_brake diffuse tint swap
    inv_slot_scale: float
    glow_rgb_lin: tuple[float, float, float] = (0.0, 0.0, 0.0)
    glow_run_rgb_lin: tuple[float, float, float] = (0.0, 0.0, 0.0)
    run_lvl: float = 0.0
    glass_w: float = 1.0
    max_opacity: float = 1.0
    behind_lens: bool = False

    fh4_pbr: tuple[bool, float] | None = None  # IsMetal, gloss
    emitting_lens: bool = False

    @property
    def is_translucent(self) -> bool:
        return self.max_opacity < 0.999


@dataclass(frozen=True)
class CoverEmitChannels:
    """Uniform-slot 4-channel cross-term emission config for one unsplit FORZA_LampCover end."""

    slot_l: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    slot_r: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    inv_scale: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    col0: tuple[float, float, float] = (0.0, 0.0, 0.0)
    col0_run: tuple[float, float, float] = (0.0, 0.0, 0.0)
    run_lvl0: float = 0.0
    col1: tuple[float, float, float] = (0.0, 0.0, 0.0)
    col2: tuple[float, float, float] = (0.0, 0.0, 0.0)
    col3: tuple[float, float, float] = (0.0, 0.0, 0.0)


FH1_HEAD_EMITTER_TECHS = frozenset({"oldhead", "hidhead", "xenonhead", "lights_gls_oldhead", "lights_gls_hidhead"})
HEAD_TECHS = frozenset({"head_light", "head_light2"}) | FH1_HEAD_EMITTER_TECHS
_RUNNING_ONLY_TECHS = frozenset(
    {
        "taillightst",
        "lights_gls_taillightst",
        "drlwhite",
        "drlred",
        "drlorange",
        "slorange",
    }
)
_TWO_STATE_TAIL_TECHS = frozenset({"taillight2s", "lights_gls_taillight2s", "lindtailside", "rindtailside"})


def dsf_slot_norm(dsf_type: int | None, dsf_colour: int | None) -> tuple[float, float]:
    """Return ``(inv_slot_scale, run_frac)`` for DSF's Driver.exe 0x008A78E0 light upload.

    ``inv_slot_scale`` normalizes ``max(g_v4LightColours[s].rgb)`` to ``lvl in [0, 1]`` where
    ``1.0`` is the slot's full brightness; ``run_frac`` is ``RUNNING_LEVEL[b3] / TYPE_SCALE[b3]``
    when ``b3`` has a dimmed daytime/running state (e.g. ``0.2`` on ``0x18``, ``0.1`` on ``0x1D``).
    """
    from dsfforza.convert import lights

    if dsf_type is None or dsf_colour is None or not 0 < dsf_type < len(lights.TYPE_SCALE):
        return 0.0, 0.0
    col = lights.LAMP_COLOUR.get(dsf_colour)
    if col is None:
        return 0.0, 0.0
    max_c = float(max(col))
    full_s = float(lights.TYPE_SCALE[dsf_type])
    if max_c <= 0.0 or full_s <= 0.0:
        return 0.0, 0.0
    inv_scale = 1.0 / (lights.VEH_COLOUR_BOOST * max_c * full_s)
    run_frac = float(lights.RUNNING_LEVEL[dsf_type]) / full_s if dsf_type in lights.RUNNING_LEVEL else 0.0
    return inv_scale, run_frac


def _r3(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    return (round(max(0.0, float(rgb[0])), 5), round(max(0.0, float(rgb[1])), 5), round(max(0.0, float(rgb[2])), 5))


def apply_fh4_chromaticity(spec: BackingSpec, chroma: tuple[float, float, float] | None) -> BackingSpec:
    """Apply scale-invariant FH4 unit chromaticity u = c / max(c) preserving peak brightness."""
    if chroma is None or spec.mask_mode == 3 or not isinstance(chroma, tuple) or len(chroma) != 3:
        return spec
    vals = []
    for c in chroma:
        if isinstance(c, bool) or not isinstance(c, (int, float)):
            return spec
        num = float(c)
        if not math.isfinite(num) or num < 0.0:
            return spec
        vals.append(num)
    c_peak = max(vals)
    if c_peak <= 0.0:
        return spec
    u = tuple(v / c_peak for v in vals)
    pk = max(spec.glow_rgb_lin)
    glow = _r3((pk * u[0], pk * u[1], pk * u[2])) if pk > 0.0 else spec.glow_rgb_lin
    rpk = max(spec.glow_run_rgb_lin)
    run = _r3((rpk * u[0], rpk * u[1], rpk * u[2])) if rpk > 0.0 else spec.glow_run_rgb_lin
    if glow == spec.glow_rgb_lin and run == spec.glow_run_rgb_lin:
        return spec
    return BackingSpec(
        glass_rgb_lin=spec.glass_rgb_lin,
        paint_scale=spec.paint_scale,
        ambient_rgb_lin=spec.ambient_rgb_lin,
        cube_scale=spec.cube_scale,
        f0=spec.f0,
        fresnel_scalar=spec.fresnel_scalar,
        env_dampner=spec.env_dampner,
        is_lamp_glass=spec.is_lamp_glass,
        is_fm4=spec.is_fm4,
        mask_mode=spec.mask_mode,
        inv_slot_scale=spec.inv_slot_scale,
        glow_rgb_lin=glow,
        glow_run_rgb_lin=run,
        run_lvl=spec.run_lvl,
        glass_w=spec.glass_w,
        max_opacity=spec.max_opacity,
        behind_lens=spec.behind_lens,
        fh4_pbr=spec.fh4_pbr,
        emitting_lens=spec.emitting_lens,
    )


def _resolve_fh1_head_glow(
    t: str, fl, inv_scale: float, run_frac: float
) -> tuple[int, float, tuple[float, float, float], tuple[float, float, float], float]:
    """Resolve DSF-calibrated glow for FH1 low-beam headlamp emitters (`FH1_HEAD_EMITTER_TECHS`).

    FH1 low-beam emitters (`dynamicLights2.x`) are off by day (`SwitchOnLights = 0`,
    `TimeOfDayA.xml`) and authored for FH1's per-channel Hable filmic tone mapper with
    +2.1 EV night exposure (`TimeOfDay.xml`), so their raw linear RGBs turn orange,
    purple-blue, or pink under DSF's luminance-preserving ClearDay Reinhard (`2F0359F4`).
    Keep Forza's disabled-bulb check (`max <= 0`, e.g. AUD_RS4_06 `hidhead`, VW_Beetle_04
    `oldhead`, DOD_ViperSRT10ACRX_12 `oldhead`) and `tex.a` mask (`mask_mode = 0`), and emit
    DSF's headlamp colour (`Driver.exe` `0x008E6F00`, halogen `WHITE` vs xenon `XENON`) at
    DSF's `0x01` full-headlight level (`VEH_COLOUR_BOOST * TYPE_SCALE[0x01]`, `0x00F3FB68`)
    and `0x1D` daytime running level (`VEH_COLOUR_BOOST * RUNNING_LEVEL[0x1D]`, `0x008E6C80`).
    See `research/lights.md`, "FH1 headlamp colour and daytime level".
    """
    from dsfforza.convert import lights
    from dsfforza.harness import forza_render as fr

    if max(fl.glow_color(fr._FH1_SIMPLE_GLOW[t][0])) <= 0.0:
        return 0, 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 0.0
    col = lights.LAMP_COLOUR[lights.TECHNIQUE_COLOUR.get(t, lights.WHITE)]
    full_scale = lights.VEH_COLOUR_BOOST * float(lights.TYPE_SCALE[0x01])
    full_glow = tuple(full_scale * float(c) for c in col)
    if run_frac > 0.0:
        run_scale = lights.VEH_COLOUR_BOOST * float(lights.RUNNING_LEVEL[0x1D])
        run_glow = tuple(run_scale * float(c) for c in col)
        return 0, inv_scale, full_glow, run_glow, run_frac
    return 0, inv_scale, full_glow, (0.0, 0.0, 0.0), 0.0


def _resolve_fh1_emitter_glow(
    t: str, fl, dsf_type: int | None, dsf_colour: int | None, inv_scale: float, run_frac: float
) -> tuple[int, float, tuple[float, float, float], tuple[float, float, float], float]:
    from dsfforza.convert import lights
    from dsfforza.harness import forza_render as fr

    if t == "fullbeam":
        # DSF has no high-beam state, and all 66 Forza `fullbeam` cars have separate low-beam
        # emitters (`oldhead`/`hidhead`/`xenonhead`/`head_light`). Keep `fullbeam` passive.
        return 0, 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 0.0
    if t in FH1_HEAD_EMITTER_TECHS:
        return _resolve_fh1_head_glow(t, fl, inv_scale, run_frac)
    if t in _TWO_STATE_TAIL_TECHS:
        if t in ("lindtailside", "rindtailside") and dsf_type in (0x04, 0x05):
            return 0, inv_scale, fl.glow_color("indicatorredlightcolor"), (0.0, 0.0, 0.0), 0.0
        return 0, inv_scale, fl.glow_color("brakecolor"), fl.glow_color("taillightcolor"), run_frac
    if t in _RUNNING_ONLY_TECHS:
        c = fl.glow_color(fr._FH1_SIMPLE_GLOW[t][0])
        return 0, inv_scale, c, c, run_frac
    if t == "drlwhiteswitch":
        c = fl.glow_color("drlwhitecolor")
        return (
            (0, inv_scale, (0.0, 0.0, 0.0), c, run_frac) if run_frac > 0.0 else (0, inv_scale, c, (0.0, 0.0, 0.0), 0.0)
        )
    if t in fr._FH1_DUAL_GLOW:
        c = fl.glow_color(fr._FH1_DUAL_GLOW[t][0])
        run_c = (0.5 * c[0], 0.5 * c[1], 0.5 * c[2]) if run_frac > 0.0 else (0.0, 0.0, 0.0)
        return 0, inv_scale, c, run_c, run_frac if run_frac > 0.0 else 0.0
    if t == "brkreverse":
        cname = "brakecolor" if (dsf_colour == lights.RED or dsf_type in (0x02, 0x18)) else "reverselightcolor"
        return 0, inv_scale, fl.glow_color(cname), (0.0, 0.0, 0.0), 0.0
    if t in ("brinl", "brinr"):
        # Forza FH1 brinl/brinr: BrakeColor * lerp(brake, indicator, ind_mode) -> 0 during
        # daytime running (research/forza-lenses-re.md §2). Pass run_frac so combined DSF
        # slots (0x19/0x1A, fallback 0x18; run_frac=0.2) stay off at lvl=0.2 (#1047).
        return 0, inv_scale, fl.glow_color("brakecolor"), (0.0, 0.0, 0.0), run_frac
    return 0, inv_scale, fl.glow_color(fr._FH1_SIMPLE_GLOW[t][0]), (0.0, 0.0, 0.0), 0.0


def _resolve_fm4_glow(
    t: str,
    fl,
    dsf_type: int | None,
    dsf_colour: int | None,
    inv_scale: float,
    run_frac: float,
) -> tuple[int, float, tuple[float, float, float], tuple[float, float, float], float]:
    """Resolve backing glow for FM4 emitting techniques (`_FM4_GLOW`).

    FM4's race shaders (`shaders_v16.fxobj`, `tail_light*` / `reverse_light*`) have no
    running-tail state: `tail_light*` emits `BrakeColor * brakeReverseAmount.x * L` only
    when braking (`research/forza-lenses-re.md`, section 2). In DSF (`Driver.exe`
    `0x008A78E0`, `0x008E6C80`, `0x008E6F00`), rear tail/brake lamps sit on combined
    `DaytimeRunning + Brakes` slots (`0x18..0x1C`, `run_frac = 0.2`), where vanilla cars
    emit `VEH_COLOUR_BOOST * RUNNING_LEVEL[b3] * LAMP_COLOUR[b2]` (`(0.587755, 0, 0)` on
    `0x18` red) while driving and `TYPE_SCALE[b3]` when braking.

    Passing FM4 `tail_light*` single-state (`run_lvl = 0.0`) multiplied `0.2` straight
    into FM4's HDR `BrakeColor` (authored for FM4's per-channel Hable filmic tone mapper
    at `0x82110788` and opaque `lights_glass` covers, up to `16,319.7` linear on
    `LEX_1_SC430_10` and `(1173.6, 1.0, 1.0)` on `TES_RoadsterS_11`), blowing out daytime
    free-roam tail lamps under DSF's luminance-preserving ClearDay Reinhard (`2F0359F4`).

    Use two-state `run_lvl = run_frac` on `RUNNING_LEVEL` slots: full braking keeps
    Forza's decoded `BrakeColor_lin` (preserving emission behind opaque `lights_glass`
    covers like `AMC_Pacer_77` and `FOR_Pinto_71`), while the daytime/night running state
    emits DSF's `VEH_COLOUR_BOOST * RUNNING_LEVEL[dsf_type] * LAMP_COLOUR[dsf_colour]`
    capped per-channel at `run_frac * BrakeColor_lin` so dim lamps (`BrakeColor_lin < 2.94`,
    e.g. `tail_light2`) keep their 5:1 brake-to-running step and zeroed bulbs stay off.
    See `research/lights.md`, "FM4 HDR BrakeColor daytime running blowout".
    """
    from dsfforza.convert import lights
    from dsfforza.harness import forza_render as fr

    glow = fl.glow_color(fr._FM4_GLOW[t][0])
    if max(glow) <= 0.0:
        return 1, 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 0.0
    if run_frac > 0.0 and dsf_type in lights.RUNNING_LEVEL:
        col = lights.LAMP_COLOUR.get(dsf_colour, lights.LAMP_COLOUR[lights.RED])
        run_scale = lights.VEH_COLOUR_BOOST * float(lights.RUNNING_LEVEL[dsf_type])
        dsf_run = tuple(run_scale * float(c) for c in col)
        run_glow = tuple(min(run_frac * float(b), r) for b, r in zip(glow, dsf_run))
        return 1, inv_scale, glow, run_glow, run_frac
    return 1, inv_scale, glow, (0.0, 0.0, 0.0), 0.0


def _resolve_backing_glow(
    technique: str,
    fl,
    *,
    fm4: bool,
    dsf_type: int | None,
    dsf_colour: int | None,
    has_head_tech: bool,
    has_fh1_head_emitter: bool,
) -> tuple[int, float, tuple[float, float, float], tuple[float, float, float], float]:
    """Resolve ``(mask_mode, inv_slot_scale, glow_rgb, glow_run_rgb, run_lvl)`` for a Forza backing/glass shader."""
    from dsfforza.convert import lights
    from dsfforza.harness import forza_render as fr

    inv_scale, run_frac = dsf_slot_norm(dsf_type, dsf_colour)
    if inv_scale <= 0.0:
        return 0, 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 0.0
    t = technique.lower()
    if t == "white_brake":
        # Decoded FH1 & FM4 shaders_v16.fxobj p0 (0.000000 max error vs Xenos emulator):
        # no additive emission; swaps diffuse tint from (1,1,1) to WhiteBrakeColor when braking.
        wc = fl.glow_color("whitebrakecolor")
        if max(wc) <= 0.0:
            return 0, 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 0.0
        return 3, inv_scale, wc, (0.0, 0.0, 0.0), run_frac
    if fm4 and t in fr._FM4_GLOW:
        return _resolve_fm4_glow(t, fl, dsf_type, dsf_colour, inv_scale, run_frac)
    if not fm4 and fr.is_forza_emitter(t, fm4=False):
        return _resolve_fh1_emitter_glow(t, fl, dsf_type, dsf_colour, inv_scale, run_frac)
    is_bare_head = dsf_type in (0x01, 0x1D) and (
        (t in ("head_light", "head_light2") and (fm4 or not has_fh1_head_emitter))
        or (t in ("textured_reflector", "reflector") and not has_head_tech)
    )
    if is_bare_head:
        from dsfforza.convert import lenses

        col = lights.LAMP_COLOUR.get(dsf_colour, lights.LAMP_COLOUR[lights.WHITE])
        glow = tuple(lights.VEH_COLOUR_BOOST * float(c) for c in col)
        if run_frac > 0.0:
            day_scale = (sum(lenses.DAY_HEAD_ALPHA) / len(lenses.DAY_HEAD_ALPHA)) / 255.0
            return 2, inv_scale, glow, tuple(day_scale * g for g in glow), run_frac
        return 2, inv_scale, glow, (0.0, 0.0, 0.0), 0.0
    if fm4 and t in ("textured_reflector", "reflector") and dsf_type in (0x04, 0x05):
        col = lights.LAMP_COLOUR.get(dsf_colour, lights.LAMP_COLOUR[lights.AMBER])
        scale = lights.VEH_COLOUR_BOOST * float(lights.TYPE_SCALE[dsf_type])
        return 2, inv_scale, tuple(scale * float(c) for c in col), (0.0, 0.0, 0.0), 0.0
    return 0, 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), 0.0


def backing_spec(
    technique: str,
    settings: dict[str, dict[str, object]],
    *,
    fm4: bool = False,
    dsf_type: int | None = None,
    dsf_colour: int | None = None,
    has_head_tech: bool = True,
    has_fh1_head_emitter: bool = False,
    behind_lens: bool = False,
) -> BackingSpec:
    """Build a decoded Forza BackingSpec (opaque FORZA_LampBacking or translucent FORZA_LampGlass)."""
    from dsfforza.harness import forza_render as fr

    fl = fr.forza_lamp_spec(technique, settings, fm4=fm4)
    is_gls = fl.family == "lamp_glass"
    gc_rgb = fl.glass_color[:3] if fl.family in ("reflector", "lamp_glass") else (1.0, 1.0, 1.0)
    amb_rgb = (0.0, 0.0, 0.0) if fl.sh_zero else fl.ambient_color
    mask_mode, inv_scale, glow_rgb, run_rgb, run_lvl = _resolve_backing_glow(
        technique,
        fl,
        fm4=fm4,
        dsf_type=dsf_type,
        dsf_colour=dsf_colour,
        has_head_tech=has_head_tech,
        has_fh1_head_emitter=has_fh1_head_emitter,
    )
    # Only lights_gls_* and reflector use GlassMaxOpacity as translucency; opaque lamp techniques
    # (e.g. reverse_light with GlassMaxOpacity=0.8) draw opaque in Forza's race pipeline.
    max_op = min(1.0, max(0.0, float(fl.glass_max_opacity))) if fl.family in ("lamp_glass", "reflector") else 1.0
    return BackingSpec(
        glass_rgb_lin=_r3(gc_rgb),
        paint_scale=round(float(fl.paint_scale), 5),
        ambient_rgb_lin=_r3(amb_rgb),
        cube_scale=round(float(fl.cube_scale), 5),
        f0=round(_fresnel_f0(float(fl.fresnel_index)), 5),
        fresnel_scalar=round(float(fl.fresnel_scalar), 5),
        env_dampner=round(min(1.0, max(0.0, float(fl.env_dampner))), 5),
        is_lamp_glass=is_gls,
        is_fm4=fm4,
        mask_mode=mask_mode,
        inv_slot_scale=round(inv_scale, 6),
        glow_rgb_lin=_r3(glow_rgb),
        glow_run_rgb_lin=_r3(run_rgb),
        run_lvl=round(run_lvl, 5),
        glass_w=round(min(1.0, max(0.0, float(fl.glass_color[3]))), 5),
        max_opacity=round(max_op, 5),
        behind_lens=behind_lens if max_op < 0.999 else False,
    )


def knockout_lens_spec() -> BackingSpec:
    """Passive alpha-knockout cover routed through FORZA_EmissiveLensReflect (cov = tex.a gating).

    Setting inv_slot_scale = -1.0 (g_v4GlowColor.w < 0) zeroes glowCol and gates reflection by
    Lights atlas alpha cov = T5[16].r so cov == 0 regions produce zero reflection ghosting (#1243).
    """
    return BackingSpec(
        glass_rgb_lin=(1.0, 1.0, 1.0),
        paint_scale=1.0,
        ambient_rgb_lin=(0.0, 0.0, 0.0),
        cube_scale=0.0,
        f0=0.04,
        fresnel_scalar=1.0,
        env_dampner=0.0,
        is_lamp_glass=False,
        is_fm4=False,
        mask_mode=0,
        inv_slot_scale=-1.0,
        glow_rgb_lin=(0.0, 0.0, 0.0),
        glow_run_rgb_lin=(0.0, 0.0, 0.0),
        run_lvl=0.0,
        emitting_lens=True,
    )


def lens_mul_spec(technique: str, settings: dict[str, dict[str, object]]) -> LensMulSpec:
    """Build a LensMulSpec from Forza Normal.xml defaults + per-car ShaderSettings.xml."""
    t = technique.lower()
    s = settings.get(t, {})
    direct = float(s.get("direct", 0.1))
    glancing = float(s.get("glancing", 0.4))
    f_scale = float(s.get("fresnelscale", 1.0))
    f_pow = float(s.get("fresnelpower", 5.0))
    f_bias = float(s.get("fresnelbiasa", 0.0))

    if t == "detail_glass_red":
        dark = float(s.get("darkvalues", 0.0))
        light = float(s.get("lightvalues", s.get("lightsvalues", 1.0)))
        scale = (round(light - dark, 5), 1.0, 1.0)
        bias = (round(dark, 5), 0.0, 0.0)
    elif t == "detail_glass_clear":
        gc = s.get("glasscolor", (0.2, 0.2, 0.2, 0.0))
        scale = (1.0, 1.0, 1.0)
        bias = tuple(round(x, 5) for x in _srgb_to_lin_rgb(gc))
    else:  # detail_glass_amber or FH4 direct tint (identity scale, no added bias)
        gc = s.get("glasscolor", (0.0, 0.0, 0.0, 0.0))
        scale = (1.0, 1.0, 1.0)
        bias = tuple(round(x, 5) for x in _srgb_to_lin_rgb(gc))
    return LensMulSpec(scale, bias, direct, glancing, f_scale, f_pow, f_bias)


def cover_spec(technique: str, settings: dict[str, dict[str, object]], *, is_rear: bool = False) -> CoverSpec:
    """Build a CoverSpec from Forza Normal.xml defaults + per-car ShaderSettings.xml."""
    t = technique.lower()
    s = settings.get(t, {})
    if t == "lights_glass":
        gc = s.get("glasscolor", (0.5, 0.5, 0.5, 0.0))
        max_op = min(1.0, max(0.0, float(s.get("glassmaxopacity", 1.0))))
        paint_scale = float(s.get("paintscale", 1.0))
        ior = float(s.get("fresnelindex", 1.65))
        f_scalar = float(s.get("fresnelscalar", 1.0))
        spec_pow = float(s.get("specularpower", 128.0))
        spec_amt = float(s.get("specularamount", 4.0))
        env_damp = float(s.get("dynamicenvlightmapdampner", 0.0))
        is_tex = True
    else:  # plain glass cover over lamps
        gc = s.get("glasscolor", (0.1, 0.1, 0.1, 0.3))
        max_op = min(1.0, max(0.0, float(s.get("glassmaxopacity", 1.0))))
        paint_scale = 1.0
        ior = float(s.get("fresnelindex", 3.55))
        f_scalar = float(s.get("fresnelscalar", 0.6))
        spec_pow = float(s.get("specularpower", 50.0))
        spec_amt = float(s.get("specularamount", 0.0))
        env_damp = float(s.get("dynamicenvlightmapdampner", 0.3))
        is_tex = False
    sc = s.get("specularcolor", (1.0, 1.0, 1.0, 0.0))
    rgb_lin = tuple(round(x, 5) for x in _srgb_to_lin_rgb(gc))
    spec_rgb_lin = tuple(round(x, 5) for x in _srgb_to_lin_rgb(sc))
    return CoverSpec(
        is_tex,
        rgb_lin,
        round(min(1.0, max(0.0, float(gc[3]))), 5),
        round(paint_scale, 5),
        round(max_op, 5),
        round(_fresnel_f0(ior), 5),
        round(f_scalar, 5),
        round(max(0.0, spec_pow), 5),
        round(max(0.0, spec_amt), 5),
        spec_rgb_lin,
        round(min(1.0, max(0.0, env_damp)), 5),
        is_rear if is_tex else False,
    )


def is_lamp_cover_glass(section_name: str, material: str, window_sections: frozenset[str] | set[str]) -> bool:
    """Whether a plain ``glass`` subsection is an exterior lamp cover (not a cabin window)."""
    if material.lower() != "glass":
        return False
    if fm.glass_name(section_name) in window_sections:
        return False
    sec = section_name.lower()
    return bool(LAMP_COVER_SEC_RE.match(sec)) or sec.startswith(LAMP_HOST_SEC_PREFIXES)


# --- Offline fx_2_0 compilation via d3dx9_36.dll ------------------------------


def _blob_bytes(blob_ptr: ctypes.c_void_p) -> bytes:
    vt = ctypes.cast(ctypes.cast(blob_ptr, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    get_ptr = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p)(vt[3])
    get_sz = ctypes.CFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p)(vt[4])
    rel = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
    data = ctypes.string_at(get_ptr(blob_ptr), get_sz(blob_ptr))
    rel(blob_ptr)
    return data


def compile_fx(source: str) -> bytes:
    """Compile HLSL .fx source into a d3dx9_36 fx_2_0 binary blob (0xFEFF0901)."""
    d3dx = ctypes.WinDLL("d3dx9_36.dll")
    d3dx.D3DXCreateEffectCompiler.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    d3dx.D3DXCreateEffectCompiler.restype = ctypes.c_long

    src_b = source.encode("latin-1")
    comp = ctypes.c_void_p()
    errs = ctypes.c_void_p()
    hr = d3dx.D3DXCreateEffectCompiler(src_b, len(src_b), None, None, 0, ctypes.byref(comp), ctypes.byref(errs))
    if errs.value:
        msg = _blob_bytes(errs).decode("latin-1", "replace")
        if hr != 0:
            raise RuntimeError(f"D3DXCreateEffectCompiler failed ({hr & 0xFFFFFFFF:#x}):\n{msg}")
    if hr != 0:
        raise RuntimeError(f"D3DXCreateEffectCompiler failed ({hr & 0xFFFFFFFF:#x})")

    vt = ctypes.cast(ctypes.cast(comp, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    compile_eff = ctypes.CFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    )(vt[59])
    rel = ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
    out_blob = ctypes.c_void_p()
    out_err = ctypes.c_void_p()
    try:
        # 0x100 = D3DXSHADER_NO_PRESHADER (matches Driver.exe's D3DXCreateEffect flag 0x107).
        hr2 = compile_eff(comp, 0x100, ctypes.byref(out_blob), ctypes.byref(out_err))
        if out_err.value:
            msg = _blob_bytes(out_err).decode("latin-1", "replace")
            if hr2 != 0:
                raise RuntimeError(f"CompileEffect failed ({hr2 & 0xFFFFFFFF:#x}):\n{msg}")
        if hr2 != 0 or not out_blob.value:
            raise RuntimeError(f"CompileEffect failed ({hr2 & 0xFFFFFFFF:#x})")
        return _blob_bytes(out_blob)
    finally:
        rel(comp)


def format_asi_header(shaders_dir: Path = SHADERS_DIR) -> str:
    """Render tools/asi/src/lamp_shaders_data.h from the compiled .fxb blobs.

    Each entry is the exact serialized GPCH CHNK v3 buffer (matching ``chnk.write_chunk``),
    so ``dsfcars.asi`` can inject missing custom GPCH chunks into vanilla ``SSIC`` in
    ``.dsfcar`` package mode without any sidecar files or runtime shader compiler.
    """
    import io

    gpchs = build_gpch_entries(shaders_dir)
    lines = [
        "// Auto-generated by `uv run dsff lamp_shaders compile`. Do not edit by hand.",
        "// Verified byte-for-byte against src/dsfforza/convert/shaders/ in CI tests.",
        "#pragma once",
        "",
        "#include <stdint.h>",
        "",
        "struct LampGpchBlob {",
        "    uint64_t uid;",
        "    const char* name;",
        "    const uint8_t* data;",
        "    uint32_t size;",
        "};",
        "",
    ]
    rows: list[tuple[str, int, str, int]] = []
    for name, (uid, entry) in gpchs.items():
        buf = io.BytesIO()
        write_chunk(buf, None, entry.children)
        blob = buf.getvalue()
        uid_u64 = struct.unpack("<Q", uid)[0]
        sym = f"kLampGpch_{name}"
        lines.append(f"static const uint8_t {sym}[{len(blob)}] = {{")
        for off in range(0, len(blob), 16):
            chunk = ", ".join(f"0x{b:02X}" for b in blob[off : off + 16])
            lines.append(f"    {chunk},")
        lines.append("};")
        lines.append("")
        rows.append((name, uid_u64, sym, len(blob)))

    lines.append(f"static constexpr uint32_t kLampGpchCount = {len(rows)};")
    lines.append("static const LampGpchBlob kLampGpchs[kLampGpchCount] = {")
    for name, uid_u64, sym, sz in rows:
        lines.append(f'    {{0x{uid_u64:016X}ULL, "{name}", {sym}, {sz}u}},')
    lines.append("};")
    lines.append("")
    return "\n".join(lines)


def compile_all(out_dir: Path = SHADERS_DIR, asi_header: Path | None = ASI_HEADER_PATH) -> dict[str, dict[str, object]]:
    """Compile all HLSL sources with d3dx9_36.dll and write .fxb blobs, manifest.json, and ASI header."""
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict[str, object]] = {}
    for name, src in HLSL_SOURCES.items():
        blob = compile_fx(src)
        (out_dir / f"{name}.fxb").write_bytes(blob)
        manifest[name] = {
            "uid": SHADER_UIDS[name].hex(),
            "bytes": len(blob),
            "hlsl_sha256": hashlib.sha256(src.encode("utf-8")).hexdigest(),
            "fxb_sha256": hashlib.sha256(blob).hexdigest(),
        }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if asi_header is not None:
        asi_header.parent.mkdir(parents=True, exist_ok=True)
        asi_header.write_text(format_asi_header(out_dir), encoding="utf-8", newline="\n")
    return manifest


def load_gpus(name: str, shaders_dir: Path = SHADERS_DIR) -> bytes:
    """Load precompiled fx_2_0 GPUS bytecode for ``name`` (zero d3dx9_36.dll dependency)."""
    path = shaders_dir / f"{name}.fxb"
    if not path.is_file():
        raise FileNotFoundError(f"missing compiled shader {path}; run `uv run dsff lamp_shaders compile`")
    return path.read_bytes()


def verify_manifest(shaders_dir: Path = SHADERS_DIR, asi_header: Path | None = ASI_HEADER_PATH) -> list[str]:
    """Return a list of problems if any .fxb blob, HLSL digest, or ASI header disagrees with manifest.json."""
    issues: list[str] = []
    mpath = shaders_dir / "manifest.json"
    if not mpath.is_file():
        return [f"missing manifest {mpath}"]
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    if set(manifest) != set(HLSL_SOURCES):
        issues.append(f"manifest keys {sorted(manifest)} != {sorted(HLSL_SOURCES)}")
    for name in HLSL_SOURCES:
        entry = manifest.get(name)
        if not entry:
            continue
        expected_hlsl = hlsl_sha256(name)
        if entry.get("hlsl_sha256") != expected_hlsl:
            issues.append(f"{name}: HLSL changed without recompiling (run `uv run dsff lamp_shaders compile`)")
        fxb = shaders_dir / f"{name}.fxb"
        if not fxb.is_file():
            issues.append(f"{name}: missing {fxb.name}")
            continue
        raw = fxb.read_bytes()
        if entry.get("fxb_sha256") != hashlib.sha256(raw).hexdigest():
            issues.append(f"{name}: {fxb.name} digest mismatch")
        if entry.get("bytes") != len(raw):
            issues.append(f"{name}: {fxb.name} length {len(raw)} != {entry.get('bytes')}")
        if entry.get("uid") != SHADER_UIDS[name].hex():
            issues.append(f"{name}: UID mismatch")
    if asi_header is not None and not issues:
        expected_hdr = format_asi_header(shaders_dir)
        if not asi_header.is_file():
            issues.append(f"missing ASI header {asi_header} (run `uv run dsff lamp_shaders compile`)")
        else:
            actual_hdr = asi_header.read_text(encoding="utf-8")
            if actual_hdr != expected_hdr:
                issues.append(f"{asi_header.name}: out of sync with shaders/ (run `uv run dsff lamp_shaders compile`)")
    return issues


# --- GPCH / GPPM / MACO / MARP builders ---------------------------------------


def _gppm_rec(
    name: str,
    ptype: int,
    vals_f: tuple[float, float, float, float] | None = None,
    vals_u: tuple[int, int, int, int] | None = None,
) -> bytes:
    vbytes = (
        struct.pack("<4I", *vals_u) if vals_u is not None else struct.pack("<4f", *(vals_f or (0.0, 0.0, 0.0, 0.0)))
    )
    h = dsf_crc32(name)
    nb = name.encode("latin-1")[:27]
    nb += b"\0" * (28 - len(nb))
    return vbytes + struct.pack("<5I", ptype, 0, 0, 0, h) + nb


def _ss_recs(tex_name: str, *, address_clamp: bool, is_cube: bool = False, mip_linear: bool = True) -> list[bytes]:
    th = dsf_crc32(tex_name)
    addr = 1 if address_clamp else 0
    recs = [
        _gppm_rec("ss_minfilter", 10, vals_u=(6, th, 1, 0)),
        _gppm_rec("ss_magfilter", 10, vals_u=(5, th, 1, 0)),
        _gppm_rec("ss_mipfilter", 10, vals_u=(7, th, 1 if mip_linear else 0, 0)),
        _gppm_rec("ss_addressu", 10, vals_u=(0, th, addr, 0)),
        _gppm_rec("ss_addressv", 10, vals_u=(1, th, addr, 0)),
    ]
    if is_cube:
        recs.append(_gppm_rec("ss_addressw", 10, vals_u=(2, th, addr, 0)))
    return recs


def _build_gppm(records: list[bytes]) -> bytes:
    return struct.pack("<4I", 1, 0x40, len(records), 0) + b"".join(records)


def _leaf(tag: str, name: str, payload: bytes, version: int = 0) -> Entry:
    return Entry(
        tag=tag,
        offset=0,
        size=len(payload),
        version=version,
        align_log2=4,
        name=name,
        name_raw=name.encode("latin-1"),
        payload=payload,
    )


def _build_gpch_entry(uid: bytes, gpvd: bytes, gppm: bytes, gpus: bytes, ts_hash: int) -> Entry:
    gpts = struct.pack("<IIQ", 12, ts_hash & 0xFFFFFFFF, 0x01CC30C71856245D)
    children = [
        _leaf("GPCI", "GPU Program UID", uid, version=0),
        _leaf("GPVD", "VertexDecl chunk", gpvd, version=1),
        _leaf("GPPM", "GPU Parameters[LittleEndian]", gppm, version=0),
        _leaf("GPTS", "GPU Source time stamps [LittleEndian]", gpts, version=0),
        _leaf("GPUS", "PC GPU code", gpus, version=0),
    ]
    return Entry(
        tag="GPCH",
        offset=0,
        size=0,
        version=0,
        align_log2=4,
        name="GPU Program Container",
        name_raw=b"GPU Program Container",
        chunk_version=3,
        children=children,
    )


def _common_vs_gppm(*, lod1: bool) -> list[bytes]:
    recs = [
        _gppm_rec("g_ObjectToWorld", 3),
        _gppm_rec("g_PanelTransforms", 6, vals_u=(0, 96, 0, 0)),
        _gppm_rec("g_v4PerPanelData", 6, vals_u=(0, 64, 0, 0)),
        _gppm_rec("g_v4LightColours", 6, vals_u=(0, 32, 0, 0)),
        _gppm_rec("g_fDamageEnabled", 1, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_mtxWorldRotationToScreen", 3),
        _gppm_rec("g_vLightMapOffsetScale", 2),
        _gppm_rec("s_CamPos", 2),
        _gppm_rec("s_FogParams", 2),
    ]
    if lod1:
        recs.append(_gppm_rec("g_WorldToCam", 3))
    return recs


def _cover_gpch_entry(name: str, uid: bytes, *, lod1: bool, shaders_dir: Path) -> Entry:
    gpus = load_gpus(name, shaders_dir)
    recs = [
        _gppm_rec("g_v4CoverGlassColor", 2, (0.01, 0.01, 0.01, 0.3)),
        _gppm_rec("g_v4CoverParams", 2, (1.0, 1.0, 0.3141, 0.6)),
        _gppm_rec("g_v4CoverFlags", 2, (0.0, 0.3, 0.0, 0.0)),
        _gppm_rec("g_v4CoverSpecColor", 2, (1.0, 1.0, 1.0, 0.0)),
        _gppm_rec("g_v4CoverEmitParams", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverEmitUv", 2, (1.0, 1.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverSlotL", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverSlotR", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverInvScale", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverCol0", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverCol0Run", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverCol1", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverCol2", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4CoverCol3", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_LightAmbVariationColBoundLower", 2, (0.31, 0.32, 0.38, 1.0)),
        _gppm_rec("g_LightAmbVariationColBoundUpper", 2, (0.48, 0.56, 0.62, 1.0)),
        _gppm_rec("g_LightAmbVariationDirection", 2, (-0.25, -0.76, -0.6, 1.0)),
        _gppm_rec("s_LightDirectionalColour", 2),
        _gppm_rec("s_LightDirectionalDirection", 2),
        _gppm_rec("s_LightSpecularColour", 2),
        _gppm_rec("s_LightSpecularDirection", 2),
        _gppm_rec("s_FogColour", 2),
        _gppm_rec("g_vec4FinalTintColour", 2, (1.0, 1.0, 1.0, 0.0)),
        _gppm_rec("g_vecShadowModifier", 2, (0.5, 0.5, 0.0, 0.0)),
        _gppm_rec("g_hCubemapLuminanceBoost", 1, (1.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_hSpecularPower", 1, (50.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_hSpecularIntensity", 1, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_samDiffuseMap", 8),
        _gppm_rec("g_samCoverEmitMap", 8),
        _gppm_rec("g_samLightMap", 8),
        _gppm_rec("g_samDecalNormalMap", 8),
        *(
            (
                _gppm_rec("g_vec4ViewportBoundaries", 2, (0.0, 0.0, 1.0, 1.0)),
                _gppm_rec("g_samSphericalEnvMap", 8),
            )
            if lod1
            else (_gppm_rec("g_samCubeMap", 8),)
        ),
        *_common_vs_gppm(lod1=lod1),
        _gppm_rec("g_texLightMap", 12, vals_u=(dsf_crc32("g_samLightMap"), 0, 0, 0)),
        _gppm_rec("g_texDecalNormalMap", 12, vals_u=(dsf_crc32("g_samDecalNormalMap"), 0, 0, 0)),
        (
            _gppm_rec("g_texSphericalEnvMap", 12, vals_u=(dsf_crc32("g_samSphericalEnvMap"), 0, 0, 0))
            if lod1
            else _gppm_rec("g_texCubeMap", 12, vals_u=(dsf_crc32("g_samCubeMap"), 0, 0, 0))
        ),
        _gppm_rec("g_texDiffuseMap", 12, vals_u=(dsf_crc32("g_samDiffuseMap"), 0, 0, 0)),
        _gppm_rec("g_texCoverEmitMap", 12, vals_u=(dsf_crc32("g_samCoverEmitMap"), 0, 0, 0)),
        *_ss_recs("g_texDiffuseMap", address_clamp=False),
        *_ss_recs("g_texCoverEmitMap", address_clamp=True),
        *_ss_recs("g_texDecalNormalMap", address_clamp=False),
        *(
            _ss_recs("g_texSphericalEnvMap", address_clamp=True, mip_linear=False)
            if lod1
            else _ss_recs("g_texCubeMap", address_clamp=True, is_cube=True)
        ),
        *_ss_recs("g_texLightMap", address_clamp=False)[:3],
    ]
    return _build_gpch_entry(uid, GPVD_STANDARD, _build_gppm(recs), gpus, struct.unpack("<I", uid[:4])[0])


def _backing_gpch_entry(name: str, uid: bytes, *, lod1: bool, translucent: bool, shaders_dir: Path) -> Entry:
    gpus = load_gpus(name, shaders_dir)
    recs = [
        _gppm_rec("g_v4BackingGlass", 2, (1.0, 1.0, 1.0, 0.3)),
        _gppm_rec("g_v4BackingAmbient", 2, (0.1, 0.1, 0.1, 0.9)),
        _gppm_rec("g_v4BackingFresnel", 2, (0.06, 1.0, 0.3, 0.0)),
        _gppm_rec("g_v4BackingFlags", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4GlowColor", 2, (0.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_v4GlowRunColor", 2, (0.0, 0.0, 0.0, 0.0)),
        *([_gppm_rec("g_v4GlassAlpha", 2, (1.0, 1.0, 0.0, 0.0))] if translucent else ()),
        _gppm_rec("g_LightAmbVariationColBoundLower", 2, (0.31, 0.32, 0.38, 1.0)),
        _gppm_rec("g_LightAmbVariationColBoundUpper", 2, (0.48, 0.56, 0.62, 1.0)),
        _gppm_rec("g_LightAmbVariationDirection", 2, (-0.25, -0.76, -0.6, 1.0)),
        _gppm_rec("s_LightDirectionalColour", 2),
        _gppm_rec("s_LightDirectionalDirection", 2),
        _gppm_rec("s_FogColour", 2),
        _gppm_rec("g_vec4FinalTintColour", 2, (1.0, 1.0, 1.0, 0.0)),
        _gppm_rec("g_vecShadowModifier", 2, (0.5, 0.5, 0.0, 0.0)),
        _gppm_rec("g_hCubemapLuminanceBoost", 1, (1.0, 0.0, 0.0, 0.0)),
        _gppm_rec("g_samDiffuseMap", 8),
        _gppm_rec("g_samLightMap", 8),
        _gppm_rec("g_samDecalNormalMap", 8),
        *(
            (
                _gppm_rec("g_vec4ViewportBoundaries", 2, (0.0, 0.0, 1.0, 1.0)),
                _gppm_rec("g_samSphericalEnvMap", 8),
            )
            if lod1
            else (_gppm_rec("g_samCubeMap", 8),)
        ),
        *_common_vs_gppm(lod1=lod1),
        _gppm_rec("g_texLightMap", 12, vals_u=(dsf_crc32("g_samLightMap"), 0, 0, 0)),
        _gppm_rec("g_texDecalNormalMap", 12, vals_u=(dsf_crc32("g_samDecalNormalMap"), 0, 0, 0)),
        (
            _gppm_rec("g_texSphericalEnvMap", 12, vals_u=(dsf_crc32("g_samSphericalEnvMap"), 0, 0, 0))
            if lod1
            else _gppm_rec("g_texCubeMap", 12, vals_u=(dsf_crc32("g_samCubeMap"), 0, 0, 0))
        ),
        _gppm_rec("g_texDiffuseMap", 12, vals_u=(dsf_crc32("g_samDiffuseMap"), 0, 0, 0)),
        *_ss_recs("g_texDiffuseMap", address_clamp=False),
        *_ss_recs("g_texDecalNormalMap", address_clamp=False),
        *(
            _ss_recs("g_texSphericalEnvMap", address_clamp=True, mip_linear=False)
            if lod1
            else _ss_recs("g_texCubeMap", address_clamp=True, is_cube=True)
        ),
        *_ss_recs("g_texLightMap", address_clamp=False)[:3],
    ]
    if uid in FH4_GPCH_UIDS:
        recs.append(_gppm_rec("g_v4FH4Backing", 2))
    return _build_gpch_entry(uid, GPVD_STANDARD, _build_gppm(recs), gpus, struct.unpack("<I", uid[:4])[0])


def build_gpch_entries(shaders_dir: Path = SHADERS_DIR) -> dict[str, tuple[bytes, Entry]]:
    """Build all active custom GPCH CHNK entries from .fxb blobs."""
    out: dict[str, tuple[bytes, Entry]] = {}

    # 1. FORZA_LensMultiply
    gpus_mul = load_gpus("FORZA_LensMultiply", shaders_dir)
    gppm_mul = _build_gppm(
        [
            _gppm_rec("g_v4LensFilterScale", 2, (1.0, 1.0, 1.0, 0.0)),
            _gppm_rec("g_v4LensFilterBias", 2, (0.0, 0.0, 0.0, 0.0)),
            _gppm_rec("g_samDiffuseMap", 8),
            _gppm_rec("g_samDecalNormalMap", 8),
        ]
        + _common_vs_gppm(lod1=False)
        + [
            _gppm_rec("g_texDiffuseMap", 12, vals_u=(dsf_crc32("g_samDiffuseMap"), 0, 0, 0)),
            _gppm_rec("g_texDecalNormalMap", 12, vals_u=(dsf_crc32("g_samDecalNormalMap"), 0, 0, 0)),
        ]
        + _ss_recs("g_texDiffuseMap", address_clamp=False)
        + _ss_recs("g_texDecalNormalMap", address_clamp=False)
    )
    out["FORZA_LensMultiply"] = (
        UID_LENS_MUL,
        _build_gpch_entry(UID_LENS_MUL, GPVD_STANDARD, gppm_mul, gpus_mul, struct.unpack("<I", UID_LENS_MUL[:4])[0]),
    )

    # 2 & 3. FORZA_LensReflect (Full + LOD1)
    for name, uid, lod1 in (
        ("FORZA_LensReflect_Full", UID_LENS_REFL_FULL, False),
        ("FORZA_LensReflect_LOD1", UID_LENS_REFL_LOD1, True),
        ("FORZA_EmissiveLensReflect_Full", UID_EMISSIVE_REFL_FULL, False),
        ("FORZA_EmissiveLensReflect_LOD1", UID_EMISSIVE_REFL_LOD1, True),
    ):
        gpus = load_gpus(name, shaders_dir)
        recs = [
            _gppm_rec("g_v4LensFresnel", 2, (0.1, 0.4, 1.0, 5.0)),
            _gppm_rec("g_fLensFresnelBiasA", 1, (0.0, 0.0, 0.0, 0.0)),
            _gppm_rec("g_hCubemapLuminanceBoost", 1, (1.0, 0.0, 0.0, 0.0)),
            _gppm_rec("g_vecShadowModifier", 2, (0.5, 0.5, 0.0, 0.0)),
            _gppm_rec("g_samLightMap", 8),
            _gppm_rec("g_samDecalNormalMap", 8),
        ]
        if lod1:
            recs += [
                _gppm_rec("g_vec4ViewportBoundaries", 2, (0.0, 0.0, 1.0, 1.0)),
                _gppm_rec("g_samSphericalEnvMap", 8),
            ]
        else:
            recs.append(_gppm_rec("g_samCubeMap", 8))
        if uid in FH4_GPCH_UIDS:
            recs += [
                _gppm_rec("g_v4GlowColor", 2),
                _gppm_rec("g_v4GlowRunColor", 2),
                _gppm_rec("g_samDiffuseMap", 8),
                _gppm_rec("g_texDiffuseMap", 12, vals_u=(dsf_crc32("g_samDiffuseMap"), 0, 0, 0)),
                *_ss_recs("g_texDiffuseMap", address_clamp=False),
            ]
        recs += _common_vs_gppm(lod1=lod1)
        recs.append(_gppm_rec("g_texLightMap", 12, vals_u=(dsf_crc32("g_samLightMap"), 0, 0, 0)))
        recs.append(_gppm_rec("g_texDecalNormalMap", 12, vals_u=(dsf_crc32("g_samDecalNormalMap"), 0, 0, 0)))
        if lod1:
            recs.append(_gppm_rec("g_texSphericalEnvMap", 12, vals_u=(dsf_crc32("g_samSphericalEnvMap"), 0, 0, 0)))
            recs += _ss_recs("g_texSphericalEnvMap", address_clamp=True, mip_linear=False)
        else:
            recs.append(_gppm_rec("g_texCubeMap", 12, vals_u=(dsf_crc32("g_samCubeMap"), 0, 0, 0)))
            recs += _ss_recs("g_texCubeMap", address_clamp=True, is_cube=True)
        recs += _ss_recs("g_texLightMap", address_clamp=False)[:3]
        recs += _ss_recs("g_texDecalNormalMap", address_clamp=False)
        out[name] = (
            uid,
            _build_gpch_entry(uid, GPVD_STANDARD, _build_gppm(recs), gpus, struct.unpack("<I", uid[:4])[0]),
        )

    # 4 & 5. FORZA_LampCover v4 (Full + LOD1)
    for name, uid, lod1 in (
        ("FORZA_LampCover_Full", UID_LAMP_COVER_FULL, False),
        ("FORZA_LampCover_LOD1", UID_LAMP_COVER_LOD1, True),
    ):
        out[name] = (uid, _cover_gpch_entry(name, uid, lod1=lod1, shaders_dir=shaders_dir))

    # 6 & 7. FORZA_LampBacking v4 (Full + LOD1, opaque)
    for name, uid, lod1 in (
        ("FORZA_LampBacking_Full", UID_LAMP_BACKING_FULL, False),
        ("FORZA_LampBacking_LOD1", UID_LAMP_BACKING_LOD1, True),
        ("FORZA_FH4LampBacking_Full", UID_FH4_BACKING_FULL, False),
        ("FORZA_FH4LampBacking_LOD1", UID_FH4_BACKING_LOD1, True),
    ):
        out[name] = (uid, _backing_gpch_entry(name, uid, lod1=lod1, translucent=False, shaders_dir=shaders_dir))

    # 8 & 9. FORZA_LampGlass v4 (Full + LOD1, translucent)
    for name, uid, lod1 in (
        ("FORZA_LampGlass_Full", UID_LAMP_GLASS_FULL, False),
        ("FORZA_LampGlass_LOD1", UID_LAMP_GLASS_LOD1, True),
    ):
        out[name] = (uid, _backing_gpch_entry(name, uid, lod1=lod1, translucent=True, shaders_dir=shaders_dir))

    out.update(decal_shaders.gpchs(shaders_dir))
    out.update(wheel_shaders.gpchs(shaders_dir))
    for name, uid in dash_shader.SHADERS.items():
        out[name] = (uid, dash_shader.gpch(shaders_dir, name))
    # Preserve append order in both the archive and ASI.
    for name in (*FH4_SHADERS, *decal_shaders.EMBOSS_UIDS, *decal_shaders.MULTI_BASE_UIDS):
        out[name] = out.pop(name)
    return out


def inject_ssic_gpchs(stream, ssic: Entry, shaders_dir: Path = SHADERS_DIR) -> int:
    """Idempotently append the custom lamp-optics GPCH entries into SSIC (DRSP[0] + MDID).

    Returns the number of GPCH entries newly added (0 if already present).
    """
    from dsfforza.formats.chnk import read_chunk

    if ssic.children is None:
        parsed = read_chunk(stream, ssic.offset)
        ssic.children = parsed.entries
    mdxn = child(ssic, "MDXN")
    if mdxn.children is None:
        mdxn.children = read_chunk(stream, mdxn.offset).entries
    drsp0 = mdxn.children[0]
    if drsp0.children is None:
        drsp0.children = read_chunk(stream, drsp0.offset).entries
    drsp4 = mdxn.children[4]
    if drsp4.children is None:
        drsp4.children = read_chunk(stream, drsp4.offset).entries
    mdid = child(drsp4, "MDID")

    existing_gpch = set()
    for drsp in mdxn.children:
        if drsp.children is None:
            drsp.children = read_chunk(stream, drsp.offset).entries
        for e in drsp.children:
            if e.tag == "GPCH":
                if e.children is None:
                    e.children = read_chunk(stream, e.offset).entries
                existing_gpch.add(leaf_bytes(stream, child(e, "GPCI")))

    mdid_raw = leaf_bytes(stream, mdid)
    existing_mdid = {mdid_raw[i : i + 8] for i in range(0, len(mdid_raw), 8)}

    gpchs = build_gpch_entries(shaders_dir)
    added_gpch = 0
    added_mdid: list[bytes] = []
    for uid, entry in gpchs.values():
        if uid not in existing_gpch:
            drsp0.children.append(copy.deepcopy(entry))
            added_gpch += 1
        if uid not in existing_mdid:
            added_mdid.append(uid)
    if added_mdid:
        mdid.payload = mdid_raw + b"".join(added_mdid)
    return added_gpch


# --- MARP / MACO builders -----------------------------------------------------


def _marp_payload(name: str, ptype: int, value_16b: bytes) -> bytes:
    nb = name.encode("latin-1")[:31]
    nb += b"\0" * (32 - len(nb))
    return nb + value_16b + struct.pack("<I", ptype)


def marp_float(name: str, v: float) -> bytes:
    return _marp_payload(name, 1, struct.pack("<f12x", float(v)))


def marp_vec4(name: str, xyzw: tuple[float, float, float, float]) -> bytes:
    return _marp_payload(name, 3, struct.pack("<4f", *(float(c) for c in xyzw)))


def marp_tex(name: str, uid8: bytes) -> bytes:
    return _marp_payload(name, 9, uid8 + bytes(8))


def marp_sortmode(val: int = 1) -> bytes:
    return _marp_payload("SortMode", 10, struct.pack("<II8x", 0, val))


def marp_rs(name: str, val: int) -> bytes:
    return _marp_payload(name, 11, struct.pack("<II8x", 0, val))


def make_mul_marps(spec: LensMulSpec, tex_uid: bytes) -> list[bytes]:
    return [
        marp_vec4("g_v4LensFilterScale", (*spec.scale, 0.0)),
        marp_vec4("g_v4LensFilterBias", (*spec.bias, 0.0)),
        marp_tex("g_texDiffuseMap", tex_uid),
        marp_tex("g_texDecalNormalMap", SHARED_DECAL_NORMAL_UID),
        marp_rs("rs_alphablendenable", 1),
        marp_rs("rs_srcblend", RS_BLEND_DESTCOLOR),
        marp_rs("rs_destblend", RS_BLEND_ZERO),
        marp_rs("rs_blendfunction", RS_BLENDOP_ADD),
        marp_rs("rs_cullmode", RS_CULL_CW),
        marp_rs("rs_zwriteenable", 0),
        marp_sortmode(1),
    ]


def make_refl_marps(
    spec: LensMulSpec, *, lod1: bool, emitter: BackingSpec | None = None, tex_uid: bytes | None = None
) -> list[bytes]:
    marps = [
        marp_vec4("g_v4LensFresnel", (spec.direct, spec.glancing, spec.fresnel_scale, spec.fresnel_power)),
        marp_float("g_fLensFresnelBiasA", spec.fresnel_bias_a),
        marp_float("g_hCubemapLuminanceBoost", 1.0),
        marp_tex("g_texDecalNormalMap", SHARED_DECAL_NORMAL_UID),
    ]
    if emitter is not None:
        if tex_uid is None:
            raise ValueError("Emitting lens needs the filter texture")
        marps += [
            marp_vec4("g_v4GlowColor", (*emitter.glow_rgb_lin, emitter.inv_slot_scale)),
            marp_vec4("g_v4GlowRunColor", (*emitter.glow_run_rgb_lin, emitter.run_lvl)),
            marp_tex("g_texDiffuseMap", tex_uid),
        ]
    if not lod1:
        marps.append(marp_tex("g_texCubeMap", SHARED_CUBEMAP_UID))
    marps += [
        marp_rs("rs_alphablendenable", 1),
        marp_rs("rs_srcblend", RS_BLEND_ONE),
        marp_rs("rs_destblend", RS_BLEND_ONE),
        marp_rs("rs_blendfunction", RS_BLENDOP_ADD),
        marp_rs("rs_cullmode", RS_CULL_CW),
        marp_rs("rs_zwriteenable", 0),
        marp_sortmode(1),
    ]
    return marps


def make_cover_marps(
    spec: CoverSpec,
    tex_uid: bytes,
    *,
    lod1: bool,
    emit_tex_uid: bytes | None = None,
    emit_enabled: bool = False,
    emit_uv: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0),
    channels: CoverEmitChannels | None = None,
) -> list[bytes]:
    ch = channels or CoverEmitChannels()
    marps = [
        marp_vec4("g_v4CoverGlassColor", (*spec.glass_rgb_lin, spec.glass_w)),
        marp_vec4("g_v4CoverParams", (spec.paint_scale, spec.max_opacity, spec.f0, spec.fresnel_scalar)),
        marp_vec4("g_v4CoverFlags", (1.0 if spec.is_textured else 0.0, spec.env_dampner, 0.0, 0.0)),
        marp_vec4("g_v4CoverSpecColor", (*spec.spec_rgb_lin, 0.0)),
        marp_vec4("g_v4CoverEmitParams", (1.0 if emit_enabled else 0.0, 0.0, 0.0, 0.0)),
        marp_vec4("g_v4CoverEmitUv", emit_uv),
        marp_vec4("g_v4CoverSlotL", ch.slot_l),
        marp_vec4("g_v4CoverSlotR", ch.slot_r),
        marp_vec4("g_v4CoverInvScale", ch.inv_scale),
        marp_vec4("g_v4CoverCol0", (*ch.col0, 0.0)),
        marp_vec4("g_v4CoverCol0Run", (*ch.col0_run, ch.run_lvl0)),
        marp_vec4("g_v4CoverCol1", (*ch.col1, 0.0)),
        marp_vec4("g_v4CoverCol2", (*ch.col2, 0.0)),
        marp_vec4("g_v4CoverCol3", (*ch.col3, 0.0)),
        marp_vec4("g_vec4FinalTintColour", (1.0, 1.0, 1.0, 0.0)),
        marp_float("g_hCubemapLuminanceBoost", 1.0),
        marp_float("g_hSpecularPower", spec.spec_power),
        marp_float("g_hSpecularIntensity", spec.spec_amount),
        marp_tex("g_texDiffuseMap", tex_uid),
        marp_tex("g_texCoverEmitMap", emit_tex_uid if emit_tex_uid is not None else tex_uid),
        marp_tex("g_texDecalNormalMap", SHARED_DECAL_NORMAL_UID),
    ]
    if not lod1:
        marps.append(marp_tex("g_texCubeMap", SHARED_CUBEMAP_UID))
    marps += [
        marp_rs("rs_alphablendenable", 1),
        marp_rs("rs_srcblend", RS_BLEND_ONE),
        marp_rs("rs_destblend", RS_BLEND_INVSRCALPHA),
        marp_rs("rs_blendfunction", RS_BLENDOP_ADD),
        marp_rs("rs_cullmode", RS_CULL_CW),
        marp_rs("rs_zwriteenable", 0),
        marp_sortmode(1),
    ]
    return marps


def make_backing_marps(spec: BackingSpec, tex_uid: bytes, *, lod1: bool, translucent: bool = False) -> list[bytes]:
    marps = [
        marp_vec4("g_v4BackingGlass", (*spec.glass_rgb_lin, spec.paint_scale)),
        marp_vec4("g_v4BackingAmbient", (*spec.ambient_rgb_lin, spec.cube_scale)),
        marp_vec4(
            "g_v4BackingFresnel", (spec.f0, spec.fresnel_scalar, spec.env_dampner, 1.0 if spec.is_lamp_glass else 0.0)
        ),
        marp_vec4("g_v4BackingFlags", (1.0 if spec.is_fm4 else 0.0, float(spec.mask_mode), spec.inv_slot_scale, 0.0)),
        marp_vec4("g_v4GlowColor", (*spec.glow_rgb_lin, 0.0)),
        marp_vec4("g_v4GlowRunColor", (*spec.glow_run_rgb_lin, spec.run_lvl)),
        *([marp_vec4("g_v4GlassAlpha", (spec.glass_w, spec.max_opacity, 0.0, 0.0))] if translucent else ()),
        marp_vec4("g_vec4FinalTintColour", (1.0, 1.0, 1.0, 0.0)),
        marp_float("g_hCubemapLuminanceBoost", 1.0),
        marp_tex("g_texDiffuseMap", tex_uid),
        marp_tex("g_texDecalNormalMap", SHARED_DECAL_NORMAL_UID),
    ]
    if spec.fh4_pbr is not None:
        metal, gloss = spec.fh4_pbr
        marps.append(marp_vec4("g_v4FH4Backing", (float(metal), gloss, 0.0, 0.0)))
    if not lod1:
        marps.append(marp_tex("g_texCubeMap", SHARED_CUBEMAP_UID))
    if translucent:
        marps += [
            marp_rs("rs_alphablendenable", 1),
            marp_rs("rs_srcblend", RS_BLEND_ONE),
            marp_rs("rs_destblend", RS_BLEND_INVSRCALPHA),
            marp_rs("rs_blendfunction", RS_BLENDOP_ADD),
            marp_rs("rs_cullmode", RS_CULL_CW),
            marp_rs("rs_zwriteenable", 0),
            marp_sortmode(1),
        ]
    else:
        marps += [
            marp_rs("rs_alphablendenable", 0),
            marp_rs("rs_cullmode", RS_CULL_CW),
            marp_rs("rs_zwriteenable", 1),
            marp_sortmode(0),
        ]
    return marps


def make_lamp_glass_marps(spec: BackingSpec, tex_uid: bytes, *, lod1: bool) -> list[bytes]:
    return make_backing_marps(spec, tex_uid, lod1=lod1, translucent=True)


def _make_marp_entry(template_marp: Entry, data: bytes) -> Entry:
    e = copy.deepcopy(template_marp)
    e.payload = data
    e.size = len(data)
    return e


def build_optics_maco(
    stream,
    template_maco: Entry,
    new_uid: bytes,
    mat_name: str,
    gpch_uid: bytes,
    colour_marps: list[bytes],
    *,
    opaque: bool = False,
) -> Entry:
    """Clone vanilla GLOBAL_Glass(_LOD1) (transparent) or Lights(_LOD1) (opaque) MACO and replace its 6 colour passes."""
    maco = copy.deepcopy(template_maco)
    mahe = child(maco, "MAHE")
    mahe.payload = new_uid + leaf_bytes(stream, mahe)[8:]
    matx = child(maco, "MATX")
    matx.payload = f"R:\\Resources\\Vehicles\\{mat_name}.matxml\x00".encode("latin-1")

    sample_marp = next(p for c in maco.children if c.tag == "MARC" for p in c.children if p.tag == "MARP")
    gp_h, gp_v = struct.unpack("<II", gpch_uid)

    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        marh = child(marc, "MARH")
        mh = list(struct.unpack_from("<10I", leaf_bytes(stream, marh)))
        pass_hash = mh[0]
        if pass_hash in COLOUR_PASSES:
            dmg_flag = 1.0 if pass_hash in DAMAGED_COLOUR_PASSES else 0.0
            pass_marps = [*colour_marps, marp_float("g_fDamageEnabled", dmg_flag)]
            mh[4], mh[5] = gp_h, gp_v
            mh[6] = pass_hash
            mh[8] = len(pass_marps)
            marh.payload = struct.pack("<10I", *mh)
            marc.children = [marh] + [_make_marp_entry(sample_marp, d) for d in pass_marps]
        elif not opaque:
            depth_marps = [
                marp_rs("rs_alphablendenable", 1),
                marp_rs("rs_cullmode", RS_CULL_CCW),
                marp_rs("rs_zwriteenable", 0),
                marp_sortmode(1),
            ]
            mh[8] = len(depth_marps)
            marh.payload = struct.pack("<10I", *mh)
            marc.children = [marh] + [_make_marp_entry(sample_marp, d) for d in depth_marps]
    return maco


# --- CLI ----------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile or verify native Forza lamp-optics GPCH shaders.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("compile", help="Compile all HLSL sources via d3dx9_36.dll into shaders/*.fxb + manifest.json.")
    sub.add_parser("verify", help="Verify shaders/*.fxb against HLSL sources and manifest.json (no DLL required).")
    args = parser.parse_args(argv)

    if args.cmd == "compile":
        manifest = compile_all()
        total = sum(int(v["bytes"]) for v in manifest.values())
        for name, info in manifest.items():
            print(f"  {name:24s} uid={info['uid']} bytes={info['bytes']:5d} sha256={str(info['fxb_sha256'])[:12]}")
        print(f"compiled {len(manifest)} shaders ({total:,} bytes) -> {SHADERS_DIR}")
        return 0

    issues = verify_manifest()
    if issues:
        for msg in issues:
            print(f"ERROR: {msg}")
        return 1
    print(f"OK: {len(HLSL_SOURCES)} shaders match manifest in {SHADERS_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
