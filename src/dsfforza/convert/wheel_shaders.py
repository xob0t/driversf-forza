"""Native DSF custom GPCH shaders for fading RGB sharp rims and HDR transparent blur discs.

See research/forza-lamps-blur-re.md §2.8 and research/wheels.md "Speed blur".

Four stride-20 (GPVD_WHEEL20) GPCH programs bundled into the SSIC payload via
``lamp_shaders.py`` and ``tools/asi/src/lamp_shaders_data.h`` (capability
``archive.wheel_shaders_v1``):

  - FORZA_WheelRim_Full  (0xF024A070): RGB Lights/Chassis shading with vanilla
    ``s9.byte3 = 0`` speed fade ``1.15 - b``, ``clip()`` at zero opacity, and
    live HDR ``g_samSphericalEnvMap`` (matching vanilla kind-0 Lights GPCH
    ``d3f06377``).
  - FORZA_WheelRim_LOD1  (0xF024A071): Exterior twin with PSSM shadows and live
    HDR ``g_samSphericalEnvMap`` (matching vanilla Lights_LOD1 GPCH ``ef85326d``).
  - FORZA_WheelBlur_Full (0xF024A072): Rotational-mean blur disc with per-ring
    spoke coverage ``tex.b = cov(r)``, separate linear specular mask ``tex.a``,
    Schlick Fresnel, live HDR ``g_samSphericalEnvMap``, and opaque ``cov(r)``-
    weighted fallback on rimless far LODs (``s9.byte3 = 1``).
  - FORZA_WheelBlur_LOD1 (0xF024A073): Exterior twin with PSSM shadows and live
    HDR ``g_samSphericalEnvMap``.
"""

from __future__ import annotations

import copy
import struct

from dsfforza.convert import decal_shaders
from dsfforza.formats.chnk import Entry, child, leaf_bytes

CAPABILITY = "archive.wheel_shaders_v1"
RIM_FULL, RIM_EXTERIOR = "FORZA_WheelRim_Full", "FORZA_WheelRim_LOD1"
BLUR_FULL, BLUR_EXTERIOR = "FORZA_WheelBlur_Full", "FORZA_WheelBlur_LOD1"
UIDS: dict[str, bytes] = {
    RIM_FULL: struct.pack("<II", 0xF024A070, 100),
    RIM_EXTERIOR: struct.pack("<II", 0xF024A071, 100),
    BLUR_FULL: struct.pack("<II", 0xF024A072, 100),
    BLUR_EXTERIOR: struct.pack("<II", 0xF024A073, 100),
}
MAT_PREFIX_RIM = "FORZA_WheelRim_"
MAT_PREFIX_BLUR = "FORZA_WheelBlur_"

# Stride-20 wheel vertex declaration matching vanilla GLOBAL_Wheel_Blur (GPCH 108/124),
# GLOBAL_Wheel_Blur_SpokeDisc (GPCH 114/120), and Lights_LOD1 (GPCH 155).
GPVD_WHEEL20 = struct.pack(
    "<I16I",
    4,
    0,
    4,
    1,
    0x1C27938A,  # POSITION:  short4  (pos / 4096, ao = pos.w / 4096)
    8,
    2,
    8,
    0x90DEEC72,  # TEXCOORD0: half2   (UV0.xy)
    9,
    4,
    2,
    0x7C473A57,  # TEXCOORD1: ubyte4  (panel, damage_panel, lightId, blur_mode)
    5,
    4,
    6,
    0xC0384D2E,  # NORMAL:    ubyte4n (spherical intact.xy)
)

_COMMON_VS = """
float4 g_PanelTransforms[96];
float4 g_v4PerPanelData[64];
float4x4 g_mtxWorldRotationToScreen;
float4x4 g_ObjectToWorld;
float3 s_CamPos;
float4 g_vLightMapOffsetScale;
float4 s_FogParams;
float4 s_FogColour;
float4 g_vec4FinalTintColour = float4(1, 1, 1, 0);
float4 g_LightAmbVariationDirection;
float4 g_LightAmbVariationColBoundLower;
float4 g_LightAmbVariationColBoundUpper;
float4 s_LightDirectionalColour;
float4 s_LightDirectionalDirection;
float4 s_LightSpecularColour;
float4 s_LightSpecularDirection;
float4 g_vecShadowModifier;
float4 g_fTexMul2;
float g_hSpecularPower = 30.0;
float g_hSpecularIntensity = 0.0;
float g_hReflectionAmount = 0.0;
float g_fCubemapFresnelMin = 0.2;
float g_hReflectionFresnelBias = 0.0;
float g_hFresnelPower = 5.0;
float g_hCubemapLuminanceBoost = 1.0;

texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state { Texture = <g_texDiffuseMap>; };
texture g_texLightMap;
sampler2D g_samLightMap = sampler_state { Texture = <g_texLightMap>; };

struct Vertex {
    float4 pos : POSITION;
    float2 uv  : TEXCOORD0;
    float4 s9  : TEXCOORD1;
    float4 nrm : NORMAL;
};

struct Pixel {
    float4 pos   : POSITION;
    float2 uv    : TEXCOORD0;
    float4 nrmAo : TEXCOORD1;
    float4 eyeF  : TEXCOORD2;
    float3 world : TEXCOORD3;
    float2 opAlw : TEXCOORD4;
    float2 lmUV  : TEXCOORD6;
    ENV_FIELDS
};

Pixel mainVS(Vertex v) {
    Pixel o;
    // Exact vanilla GPCH 120/124 speed-blur opacity (Vehicles_Functions.hlsl:523, 614-620):
    // s9.w = 0 -> saturate(1.15 - b)     (sharp rim fades out)
    // s9.w = 1 -> 1.0                    (always drawn, e.g. rimless far LOD 5)
    // s9.w = 2 -> saturate(2.5*b - 0.15) (blur disc fades in)
    float b = 1.15 * g_v4PerPanelData[(int)v.s9.y].y;
    float t = v.s9.w - 1.0;
    float fadeIn = saturate(t);
    float baseOp = 1.0 - fadeIn;
    float opacity = saturate(t * (b * (1.0 + 1.5 * fadeIn) - 0.15) + baseOp);
    float isAlways = (v.s9.w > 0.5 && v.s9.w < 1.5) ? 1.0 : 0.0;

    float4 local = float4(v.pos.xyz * 0.000244140625, 1.0);
    int j = (int)(v.s9.x * 3.0);
    float4 tx = g_PanelTransforms[j];
    float4 ty = g_PanelTransforms[j + 1];
    float4 tz = g_PanelTransforms[j + 2];
    float3 rotP = float3(dot(tx, local), dot(ty, local), dot(tz, local));

    o.pos = mul(float4(rotP, 1.0), g_mtxWorldRotationToScreen);
    o.world = rotP + g_ObjectToWorld[3].xyz;
    float3 vv = s_CamPos - o.world;
    float fog = saturate(saturate(o.pos.w * s_FogParams.x - s_FogParams.y) * s_FogParams.z);
    o.eyeF = float4(vv, fog);

    float2 a = v.nrm.xy * 6.28318548 - 3.14159274;
    float sT, cT, sP, cP;
    sincos(a.y, sT, cT);
    sincos(a.x, sP, cP);
    float3 nObj = float3(sT * sP, cP, cT * sP);
    float3 wn = float3(dot(tx.xyz, nObj), dot(ty.xyz, nObj), dot(tz.xyz, nObj));
    o.nrmAo = float4(wn, v.pos.w * 0.000244140625);
    o.uv = v.uv;
    o.opAlw = float2(opacity, isAlways);
    o.lmUV = o.world.xz * g_vLightMapOffsetScale.xy + g_vLightMapOffsetScale.zw;
    ENV_VERTEX
    return o;
}
"""

_RIM_PS = """
float g_hSpecAlphaMask = 0.0;

float4 mainPS(Pixel i) : COLOR0 {
    float op = i.opAlw.x;
    // Discard once fully faded out at speed so stopped spokes write neither color nor Z.
    clip(op - 0.0039);
    float4 tex = tex2D(g_samDiffuseMap, i.uv);
    float3 N = normalize(i.nrmAo.xyz);
    float3 V = normalize(i.eyeF.xyz);
    float ao = i.nrmAo.w;

    float2 lm = tex2D(g_samLightMap, i.lmUV).xy;
    float ambAmt = (lm.x * 0.4 + 0.6) * ao;
    float dirAmt = sunlight(i.world, saturate(2.0 * lm.y)) * (1.0 + 0.66 * (ao - 1.0));
    float3 ambCol = g_LightAmbVariationColBoundUpper.rgb
                  - dot(N, g_LightAmbVariationDirection.xyz) * g_LightAmbVariationColBoundLower.rgb;
    float3 diffuse = ambAmt * ambCol
                   + dirAmt * max(0.0, dot(N, -s_LightDirectionalDirection.xyz)) * s_LightDirectionalColour.rgb;

    float3 Rl = reflect(s_LightSpecularDirection.xyz, N);
    float sp = pow(max(0.0001, dot(Rl, V)), g_hSpecularPower);
    float specMask = lerp(1.0, tex.a, g_hSpecAlphaMask);
    float3 spec = sp * g_hSpecularIntensity * specMask * s_LightSpecularColour.rgb * dirAmt;

    float shadowMod = dirAmt * g_vecShadowModifier.x + ambAmt * g_vecShadowModifier.y + g_vecShadowModifier.z;
    float edge = saturate(1.0 - dot(N, V));
    float fres = max(g_fCubemapFresnelMin, saturate(pow(max(0.0001, edge), g_hFresnelPower)) + g_hReflectionFresnelBias);
    float reflCoeff = tex.g * fres * g_hReflectionAmount * shadowMod * g_fTexMul2.z;
    ENV_SAMPLE
    float3 refl = saturate(reflCoeff * env);

    float3 rgb = diffuse * tex.rgb + spec + refl;
    rgb = lerp(rgb, s_FogColour.rgb, i.eyeF.w);
    rgb = lerp(rgb, g_vec4FinalTintColour.rgb, g_vec4FinalTintColour.a);
    return float4(clamp(rgb, 0.0, 6.0), op);
}
"""

_BLUR_PS = """
float4 g_vec4WheelBlurColour = float4(1, 1, 1, 1);

float4 mainPS(Pixel i) : COLOR0 {
    float4 tex = tex2D(g_samDiffuseMap, i.uv);
    float isAlways = i.opAlw.y;
    // tex.b is hardware sRGB-decoded linear spoke coverage cov(r);
    // on rimless far LODs (s9.w == 1, no rotor/caliper behind), draw opaque
    // cov(r)*rim over dark backdrop instead of leaving a see-through hole.
    float alpha = lerp(tex.b * i.opAlw.x, 1.0, isAlways);
    clip(alpha - 0.0039);

    float3 N = normalize(i.nrmAo.xyz);
    float3 V = normalize(i.eyeF.xyz);
    float ao = i.nrmAo.w;

    float2 lm = tex2D(g_samLightMap, i.lmUV).xy;
    float ambAmt = (lm.x * 0.4 + 0.6) * ao;
    float dirAmt = sunlight(i.world, saturate(2.0 * lm.y)) * (1.0 + 0.66 * (ao - 1.0));
    float3 ambCol = g_LightAmbVariationColBoundUpper.rgb
                  - dot(N, g_LightAmbVariationDirection.xyz) * g_LightAmbVariationColBoundLower.rgb;
    float3 diffuse = ambAmt * ambCol
                   + dirAmt * max(0.0, dot(N, -s_LightDirectionalDirection.xyz)) * s_LightDirectionalColour.rgb;

    float3 Rl = reflect(s_LightSpecularDirection.xyz, N);
    float sp = pow(max(0.0001, dot(Rl, V)), g_hSpecularPower);
    float3 spec = sp * g_hSpecularIntensity * tex.a * s_LightSpecularColour.rgb * dirAmt;

    float shadowMod = dirAmt * g_vecShadowModifier.x + ambAmt * g_vecShadowModifier.y + g_vecShadowModifier.z;
    float edge = saturate(1.0 - dot(N, V));
    float fres = max(g_fCubemapFresnelMin, saturate(pow(max(0.0001, edge), g_hFresnelPower)) + g_hReflectionFresnelBias);
    float reflCoeff = tex.g * fres * g_hReflectionAmount * shadowMod * g_fTexMul2.z;
    ENV_SAMPLE
    float3 refl = saturate(reflCoeff * env);

    float3 albedo = tex.r * g_vec4WheelBlurColour.rgb;
    float3 rgb = diffuse * albedo + spec + refl;
    rgb *= lerp(1.0, tex.b, isAlways);
    rgb = lerp(rgb, s_FogColour.rgb, i.eyeF.w);
    rgb = lerp(rgb, g_vec4FinalTintColour.rgb, g_vec4FinalTintColour.a);
    return float4(clamp(rgb, 0.0, 6.0), alpha);
}
"""

_TECH = """
technique Tech {
    pass P0 {
        VertexShader = compile vs_3_0 mainVS();
        PixelShader  = compile ps_3_0 mainPS();
    }
}
"""


def sources(env_snippets) -> dict[str, str]:
    out: dict[str, str] = {}
    # Both Full (kind 0, player car in gameplay: vanilla Lights d3f06377) and LOD1 (kind 2:
    # vanilla Lights_LOD1 ef85326d) sample DSF's live HDR g_samSphericalEnvMap rather than
    # the static LDR cubemap 00122b6970fa1227; LOD1 adds PSSM shadows.
    decl, fields, vertex, sample = env_snippets(lod1=True)
    for name in (RIM_FULL, RIM_EXTERIOR, BLUR_FULL, BLUR_EXTERIOR):
        lod1 = name in (RIM_EXTERIOR, BLUR_EXTERIOR)
        is_blur = name in (BLUR_FULL, BLUR_EXTERIOR)
        shadows = decal_shaders._PSSM if lod1 else "float sunlight(float3 world, float distant) { return distant; }\n"
        pixel = _BLUR_PS if is_blur else _RIM_PS
        body = (
            (_COMMON_VS + pixel)
            .replace("ENV_FIELDS", fields)
            .replace("ENV_VERTEX", vertex)
            .replace("ENV_SAMPLE", sample)
        )
        out[name] = decl + shadows + body + _TECH
    return out


def _parameters(name: str) -> bytes:
    from dsfforza.convert import lamp_shaders as ls

    lod1 = name in (RIM_EXTERIOR, BLUR_EXTERIOR)
    is_blur = name in (BLUR_FULL, BLUR_EXTERIOR)
    rec = ls._gppm_rec
    params = [
        rec("g_PanelTransforms", 6, vals_u=(0, 96, 0, 0)),
        rec("g_v4PerPanelData", 6, vals_u=(0, 64, 0, 0)),
        rec("g_ObjectToWorld", 3),
        rec("g_mtxWorldRotationToScreen", 3),
        *(
            rec(n, 2)
            for n in (
                "s_CamPos",
                "s_FogColour",
                "s_FogParams",
                "g_vLightMapOffsetScale",
                "s_LightDirectionalColour",
                "s_LightDirectionalDirection",
                "s_LightSpecularColour",
                "s_LightSpecularDirection",
                "g_vecShadowModifier",
            )
        ),
        rec("g_LightAmbVariationColBoundLower", 2, (0.31, 0.32, 0.38, 1.0)),
        rec("g_LightAmbVariationColBoundUpper", 2, (0.48, 0.56, 0.62, 1.0)),
        rec("g_LightAmbVariationDirection", 2, (-0.25, -0.76, -0.6, 1.0)),
        rec("g_vec4FinalTintColour", 2, (1.0, 1.0, 1.0, 0.0)),
        rec("g_fTexMul2", 2, (1.0, 1.0, 1.0, 0.0)),
        *(
            rec(n, 1, (v, 0.0, 0.0, 0.0))
            for n, v in (
                ("g_hSpecularPower", 30.0),
                ("g_hSpecularIntensity", 0.0),
                ("g_hReflectionAmount", 0.0),
                ("g_fCubemapFresnelMin", 0.2),
                ("g_hReflectionFresnelBias", 0.0),
                ("g_hFresnelPower", 5.0),
                ("g_hCubemapLuminanceBoost", 1.0),
            )
        ),
    ]
    if is_blur:
        params.append(rec("g_vec4WheelBlurColour", 2, (1.0, 1.0, 1.0, 1.0)))
    else:
        params.append(rec("g_hSpecAlphaMask", 1, (0.0, 0.0, 0.0, 0.0)))

    textures: dict[str, str] = {
        "DiffuseMap": "samDiffuseMap",
        "LightMap": "samLightMap",
        "SphericalEnvMap": "samSphericalEnvMap",
    }
    params.extend(
        [
            rec("g_WorldToCam", 3),
            rec("g_vec4ViewportBoundaries", 2, (0.0, 0.0, 1.0, 1.0)),
        ]
    )
    columns: list[str] = []
    if lod1:
        columns = ["g_WorldToView", "g_mtxWorldToTexture_0", "g_mtxWorldToLightView_0"]
        textures["PSSM"] = "sPSSM"
        params.extend(
            [
                rec("g_shadowReceiveOffset", 1, (-0.002, 0.0, 0.0, 0.0)),
                rec("g_shadowDepthOffset", 1),
                rec("g_vBlendParams", 2, (25.0, 15.0, 40.0, 0.0)),
                rec("g_vDepthBounds_01", 2, (0.0, 1.0, 0.0, 1.0)),
                rec("g_vPSSMSize", 2, (512.0, 512.0, 0.0, 0.0)),
            ]
        )
    params.extend(rec(f"{m}_Column{i}", 2) for m in columns for i in range(4))
    for tex, sampler in textures.items():
        t, s = "g_tex" + tex, "g_" + sampler
        params.extend([rec(s, 8), rec(t, 12, vals_u=(ls.dsf_crc32(s), 0, 0, 0))])
        if tex == "PSSM":
            params.extend(
                rec(key, 10, vals_u=(index, ls.dsf_crc32(t), value, 0))
                for key, index, value in (
                    ("ss_minfilter", 6, 0),
                    ("ss_magfilter", 5, 0),
                    ("ss_mipfilter", 7, 0),
                    ("ss_addressu", 0, 1),
                    ("ss_addressv", 1, 1),
                )
            )
        else:
            params.extend(
                ls._ss_recs(
                    t,
                    address_clamp=tex in ("CubeMap", "SphericalEnvMap"),
                    is_cube=tex == "CubeMap",
                    mip_linear=tex != "SphericalEnvMap",
                )
            )
    return ls._build_gppm(params)


def gpchs(shaders_dir) -> dict[str, tuple[bytes, Entry]]:
    from dsfforza.convert import lamp_shaders as ls

    return {
        name: (
            uid,
            ls._build_gpch_entry(
                uid,
                GPVD_WHEEL20,
                _parameters(name),
                ls.load_gpus(name, shaders_dir),
                struct.unpack_from("<I", uid)[0],
            ),
        )
        for name, uid in UIDS.items()
    }


def make_rim_marps(
    tex_uid: bytes,
    *,
    lod1: bool,
    intensity: float,
    power: float,
    reflection: float,
    fresnel_power: float,
    bias: float,
    fresnel_min: float = 0.2,
    spec_alpha_mask: float = 0.0,
) -> list[bytes]:
    from dsfforza.convert import lamp_shaders as ls

    marps = [
        ls.marp_float("g_hSpecularPower", power),
        ls.marp_float("g_hSpecularIntensity", intensity),
        ls.marp_float("g_hReflectionAmount", reflection),
        ls.marp_float("g_fCubemapFresnelMin", fresnel_min),
        ls.marp_float("g_hReflectionFresnelBias", bias),
        ls.marp_float("g_hFresnelPower", fresnel_power),
        ls.marp_float("g_hSpecAlphaMask", spec_alpha_mask),
        ls.marp_float("g_hCubemapLuminanceBoost", 1.0),
        ls.marp_vec4("g_vec4FinalTintColour", (1.0, 1.0, 1.0, 0.0)),
        ls.marp_tex("g_texDiffuseMap", tex_uid),
    ]
    _ = lod1
    # Match vanilla GLOBAL_Wheel_Blur(_LOD1): alpha-blended SortMode 1 with Z-write ON so
    # 0 mph sharp spokes self-occlude cleanly; PS clip(opacity - 0.0039) skips Z-write at speed.
    marps.extend(
        [
            ls.marp_rs("rs_alphablendenable", 1),
            ls.marp_rs("rs_srcblend", ls.RS_BLEND_SRCALPHA),
            ls.marp_rs("rs_destblend", ls.RS_BLEND_INVSRCALPHA),
            ls.marp_rs("rs_blendfunction", ls.RS_BLENDOP_ADD),
            ls.marp_rs("rs_cullmode", ls.RS_CULL_CW),
            ls.marp_rs("rs_zwriteenable", 1),
            ls.marp_sortmode(1),
        ]
    )
    return marps


def make_blur_marps(
    tex_uid: bytes,
    *,
    lod1: bool,
    params: dict[str, float] | None = None,
) -> list[bytes]:
    from dsfforza.convert import lamp_shaders as ls

    p = params or {}
    marps = [
        ls.marp_float("g_hSpecularPower", p.get("g_hSpecularPower", 30.0)),
        ls.marp_float("g_hSpecularIntensity", p.get("g_hSpecularIntensity", 0.0)),
        ls.marp_float("g_hReflectionAmount", p.get("g_hReflectionAmount", 0.0)),
        ls.marp_float("g_fCubemapFresnelMin", p.get("g_fCubemapFresnelMin", 0.2)),
        ls.marp_float("g_hReflectionFresnelBias", p.get("g_hReflectionFresnelBias", 0.0)),
        ls.marp_float("g_hFresnelPower", p.get("g_hFresnelPower", 5.0)),
        ls.marp_float("g_hCubemapLuminanceBoost", 1.0),
        ls.marp_vec4("g_vec4FinalTintColour", (1.0, 1.0, 1.0, 0.0)),
        ls.marp_tex("g_texDiffuseMap", tex_uid),
    ]
    _ = lod1
    # Match vanilla GLOBAL_Wheel_Blur_SpokeDisc(_LOD1): alpha-blended SortMode 1, Z-write OFF.
    marps.extend(
        [
            ls.marp_rs("rs_alphablendenable", 1),
            ls.marp_rs("rs_srcblend", ls.RS_BLEND_SRCALPHA),
            ls.marp_rs("rs_destblend", ls.RS_BLEND_INVSRCALPHA),
            ls.marp_rs("rs_blendfunction", ls.RS_BLENDOP_ADD),
            ls.marp_rs("rs_cullmode", ls.RS_CULL_CW),
            ls.marp_rs("rs_zwriteenable", 0),
            ls.marp_sortmode(1),
        ]
    )
    return marps


def build_wheel_maco(
    stream,
    template_maco: Entry,
    new_uid: bytes,
    mat_name: str,
    gpch_uid: bytes,
    colour_marps: list[bytes],
    *,
    zwrite_depth: bool = False,
) -> Entry:
    """Clone a stride-20 vanilla wheel MACO (GLOBAL_Wheel_Blur(_LOD1) or SpokeDisc(_LOD1)),
    keeping its stride-20 depth/shadow passes and replacing its 6 colour passes."""
    from dsfforza.convert import lamp_shaders as ls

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
        if pass_hash in ls.COLOUR_PASSES:
            mh[4], mh[5] = gp_h, gp_v
            mh[6] = pass_hash
            mh[8] = len(colour_marps)
            marh.payload = struct.pack("<10I", *mh)
            marc.children = [marh] + [ls._make_marp_entry(sample_marp, d) for d in colour_marps]
        else:
            depth_marps = [
                ls.marp_float("g_shadowCastOffset", -0.0005),
                ls.marp_float("g_shadowReceiveOffset", -0.002),
                ls.marp_rs("rs_alphablendenable", 1),
                ls.marp_rs("rs_cullmode", ls.RS_CULL_CCW),
                *(() if zwrite_depth else (ls.marp_rs("rs_zwriteenable", 0),)),
                ls.marp_sortmode(1),
            ]
            mh[8] = len(depth_marps)
            marh.payload = struct.pack("<10I", *mh)
            marc.children = [marh] + [ls._make_marp_entry(sample_marp, d) for d in depth_marps]
    return maco
