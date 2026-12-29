"""Live paint and alpha coverage on the DSF vehicle vertex format.

See research/forza-decal-re.md, Stage 2. The lamp compiler bundles these
programs into the same SSIC payload for archive and package installations.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

CAPABILITY = "archive.decal_shaders_v1"
TRIM_CAPABILITY = "archive.trim_shaders_v1"
EMBOSS_CAPABILITY = "archive.cockpit_emboss_v1"
MULTI_BASE_CAPABILITY = "archive.multi_base_v1"
TRIM_FULL, TRIM_EXTERIOR = "FORZA_Trim_Full", "FORZA_Trim_LOD1"
TRIM_UIDS = {
    TRIM_FULL: struct.pack("<II", 0xF024A050, 100),
    TRIM_EXTERIOR: struct.pack("<II", 0xF024A051, 100),
}
EMBOSS_LOD1 = "FORZA_CockpitEmboss_LOD1"
EMBOSS_UIDS = {
    EMBOSS_LOD1: struct.pack("<II", 0xF024A081, 100),
}
FULL = "FORZA_Decal_Full"
EXTERIOR = "FORZA_Decal_LOD1"
DEPTH = "FORZA_DecalDepth"
UIDS = {
    name: struct.pack("<II", value, 100)
    for name, value in ((FULL, 0xF024A040), (EXTERIOR, 0xF024A041), (DEPTH, 0xF024A044))
}
DAMAGED_DEPTH = 0xC41D2DA4
CLEAN_DEPTH = 0x55B3FEFD

# One seven-sheet program per pass covers all 53 Xbox cars (research/paint.md).
# Keep the single-base UIDs and the original SSIC order intact.
MULTI_BASE_NAMES = {
    FULL: "FORZA_DecalMulti_Full",
    EXTERIOR: "FORZA_DecalMulti_LOD1",
    DEPTH: "FORZA_DecalMultiDepth",
    TRIM_FULL: "FORZA_TrimMulti_Full",
    TRIM_EXTERIOR: "FORZA_TrimMulti_LOD1",
}
MULTI_BASE_UIDS = {name: struct.pack("<II", 0xF024A090 + i, 100) for i, name in enumerate(MULTI_BASE_NAMES.values())}
BASE_TEXTURES = ("g_texDiffuseMap", *(f"g_texBase{i}" for i in range(1, 7)))
_TINT_DELTA = "g_vec3TintColour3MinusTintColour2"


def make_base_marps(sheet_uids: list[bytes]) -> list[bytes]:
    """Texture MARPs for one multi-base MARC, including sheet zero. Repeat its UID in unused slots."""
    from dsfforza.convert import lamp_shaders as ls

    if not 1 <= len(sheet_uids) <= len(BASE_TEXTURES):
        raise ValueError(f"expected 1..{len(BASE_TEXTURES)} base texture UIDs")
    if any(len(uid) != 8 for uid in sheet_uids):
        raise ValueError("base texture UIDs must be 8 bytes")
    padded = sheet_uids + [sheet_uids[0]] * (len(BASE_TEXTURES) - len(sheet_uids))
    return [ls.marp_tex(name, uid) for name, uid in zip(BASE_TEXTURES, padded)]


@dataclass(frozen=True)
class EmbossSpec:
    """Material parameters for FORZA_CockpitEmboss_LOD1 (kind 1 tangent-space emboss)."""

    clip: float = -1.0  # -1.0 opaque, 0.5 cutout
    normal_scale: float = 1.0  # signed FH4 4005214566 scale (-8..+8)
    gloss: tuple[float, float, float, float] = (0.03, 24.0, 0.04, 0.0)  # (spec, power, F0, FresnelScalar)
    tint: tuple[float, float, float, float] = (1.0, 1.0, 1.0, 0.0)  # (linear RGB scale, 0)


def make_emboss_marps(spec: EmbossSpec, diffuse_uid: bytes, normal_uid: bytes) -> list[bytes]:
    """Build colour-pass MARPs for a FORZA_CockpitEmboss_LOD1 material."""
    from dsfforza.convert import lamp_shaders as ls

    return [
        ls.marp_tex("g_texDiffuseMap", diffuse_uid),
        ls.marp_tex("g_texNormalMap", normal_uid),
        ls.marp_float("g_fAlphaClip", spec.clip),
        ls.marp_float("g_fNormalScale", spec.normal_scale),
        ls.marp_vec4("g_v4EmbossGloss", spec.gloss),
        ls.marp_vec4("g_v4EmbossTint", spec.tint),
        ls.marp_sortmode(0),
    ]


# GPCH 48/53, 14/26 and 17/29. The same transform must reach the
# shadow map as reaches the eye. Undamaged passes never morph s12.
_TRANSFORM = """
float4 g_PanelTransforms[96], g_v4PerPanelData[64];
float4x4 g_ObjectToWorld;
float g_fDamageEnabled, g_fAlphaClip;
texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state { Texture = <g_texDiffuseMap>; };
/*BASE_SAMPLERS*/struct Vertex {
    float4 pos : POSITION;
    float4 uv : TEXCOORD0;
    float4 panel : TEXCOORD1;
    float4 normal : NORMAL;
    float4 crushed : TEXCOORD4;
};

float3 transform(Vertex v, out float3 normal, out float2 damage/*FIBRE_OUT*/) {
    float3 p = v.pos.xyz / 4096;
    float4 data = g_v4PerPanelData[(int)v.panel.y];
    float scratch = trunc(data.w * 0.1);
    damage.x = g_fDamageEnabled * (data.x - (data.w - 10*scratch - 0.5)*p.x);
    damage.y = 2*(1 - g_fDamageEnabled*(2*frac(data.y) - (0.01*scratch-0.5)*p.x));
    float4 local = float4(lerp(p, v.crushed.xyz, damage.x), 1);
    float4 angles = v.normal * 6.28318548 - 3.14159274;
    float2 a = angles.xy + damage.x * angles.zw;
    float3 n = float3(sin(a.y)*sin(a.x), cos(a.x), cos(a.y)*sin(a.x));
    int j = (int)v.panel.x * 3;
    float4 x = g_PanelTransforms[j], y = g_PanelTransforms[j+1], z = g_PanelTransforms[j+2];
/*FIBRE_FRAME*/    normal = float3(dot(x.xyz,n), dot(y.xyz,n), dot(z.xyz,n));
    return float3(dot(x,local), dot(y,local), dot(z,local));
}
"""
_COMMON = _TRANSFORM.replace("/*FIBRE_OUT*/", "").replace("/*FIBRE_FRAME*/", "")
# Build the tangent from the very same crushed angles and panel rotation as
# the normal. The later g_hDecalDamageScale applies only to the wear input.
_TRIM_VERTEX = """    float3 polar = float3(sin(a.y)*cos(a.x), -sin(a.x), cos(a.y)*cos(a.x));
    float3 azimuth = float3(cos(a.y), 0, -sin(a.y));
    float3 fibre = polar*cos(v.crushed.w) + azimuth*sin(v.crushed.w);
    axis = float3(dot(x.xyz,fibre), dot(y.xyz,fibre), dot(z.xyz,fibre));
"""
_TRIM_COMMON = _TRANSFORM.replace("/*FIBRE_OUT*/", ", out float3 axis").replace("/*FIBRE_FRAME*/", _TRIM_VERTEX)
_TECH = """
technique Tech {
    pass P0 {
        VertexShader = compile vs_3_0 mainVS();
        PixelShader = compile ps_3_0 mainPS();
    }
}
"""


def _projection(name: str) -> str:
    columns = [f"{name}_Column{i}" for i in range(4)]
    terms = " + ".join(f"p.{axis}*{col}" for axis, col in zip("xyzw", columns))
    return f"float4 {', '.join(columns)};\nfloat4 project_{name}(float4 p) {{return {terms};}}\n"


_VIEW = _projection("g_WorldToView")
_DEPTH = (
    _COMMON
    + _VIEW
    + _projection("g_ViewToProj")
    + """
float4 g_vDepthBounds, g_vBiasSetting;
struct Shadow {
    float4 pos : POSITION;
    float2 uv : TEXCOORD0;
    float2 zw : TEXCOORD9;
};
Shadow mainVS(Vertex v) {
    Shadow o;
    float3 n;
    float2 d;
    float3 world = transform(v,n,d) + g_ObjectToWorld[3].xyz;
    float4 view = project_g_WorldToView(float4(world,1));
    o.pos = project_g_ViewToProj(view);
    o.zw = view.zw;
    o.uv = v.uv.xy;
    return o;
}
float4 mainPS(Shadow i) : COLOR0 {
    float z = saturate((-i.zw.x/i.zw.y - g_vDepthBounds.x)/(g_vDepthBounds.y - g_vDepthBounds.x));
    z += (abs(ddx(z))+abs(ddy(z))) * g_vBiasSetting.x + g_vBiasSetting.y;
    clip(BASE_SAMPLE.a - g_fAlphaClip);
    float4 bytes;
    [unroll] for (int k=0;k<4;k++) {
        bytes[k] = floor(z*256);
        z = frac(z*256);
    }
    return bytes / 255;
}
"""
    + _TECH
)

# GPCH 26/29: four overlapping bilinear depth comparisons, followed by
# the fade to the city light map. The packed depth sampler is point-filtered.
_PSSM = (
    _VIEW
    + _projection("g_mtxWorldToLightView_0")
    + _projection("g_mtxWorldToTexture_0")
    + """
float4 g_vBlendParams, g_vPSSMSize, g_vDepthBounds_01;
float g_shadowReceiveOffset, g_shadowDepthOffset;
texture g_texPSSM;
sampler2D g_sPSSM = sampler_state { Texture = <g_texPSSM>; };

float visibility(float2 uv, float z) {
    float4 packed = tex2D(g_sPSSM, uv);
    return step(z, dot(packed, float4(255.0/256,255.0/65536,255.0/16777216,255.0/4294967296.0)));
}

float sunlight(float3 world, float distant) {
    float4 p = float4(world,1);
    float4 view = project_g_WorldToView(p);
    float4 light = project_g_mtxWorldToLightView_0(p);
    float4 coords = project_g_mtxWorldToTexture_0(p);
    float z = saturate((-light.z/light.w - g_vDepthBounds_01.x)/(g_vDepthBounds_01.y-g_vDepthBounds_01.x));
    z = lerp(saturate(z + g_shadowDepthOffset - 0.0005), 1, g_shadowReceiveOffset);
    float2 uv = coords.xy/coords.w;
    float2 f = frac(uv*g_vPSSMSize.xy);
    float3 wx = float3(1-f.x, 1, f.x), wy = float3(1-f.y, 1, f.y);
    float sum = 0;
    [unroll] for(int y=0;y<3;y++)
        [unroll] for(int x=0;x<3;x++)
            sum += wx[x]*wy[y]*visibility(uv+float2(x-1,y-1)/g_vPSSMSize.xy,z);
    float fade = saturate((-view.z/max(view.w,0.0001) - g_vBlendParams.x)/g_vBlendParams.y);
    return lerp(sum*0.25,distant,fade);
}
"""
)

_COLOUR = """
float4x4 g_mtxWorldRotationToScreen;
float3 s_CamPos;
float4 g_vLightMapOffsetScale, s_FogParams, s_FogColour, g_vec4FinalTintColour;
float4 g_LightAmbVariationDirection, g_LightAmbVariationColBoundUpper, g_LightAmbVariationColBoundLower;
float4 s_LightDirectionalColour, s_LightSpecularColour, s_LightDirectionalDirection, s_LightSpecularDirection;
float4 g_vecShadowModifier, g_fTexMul2, g_vecDirtinessDecalControl;
float3 g_vec3TintColour2/*TINT_DELTA*/;
float g_hCustomFresnelPower, g_hCustomReflectionAmount, g_hCubemapLuminanceBoost;
float g_hSecondSpecularIntensity, g_hSecondSpecularPower;
float g_fresnelpower, g_fresnelbias, g_OneMinusFresnelbias, g_hDecalDamageScale;
float4 g_v4DecalMode, g_v4DecalGloss, g_v4DecalTint;
texture g_texLightMap, g_texDecalNormalMap, g_texDirtinessDecalMap;
sampler2D g_samLightMap = sampler_state { Texture = <g_texLightMap>; };
sampler2D g_samDecalNormalMap = sampler_state { Texture = <g_texDecalNormalMap>; };
sampler2D g_samDirtinessDecalMap = sampler_state { Texture = <g_texDirtinessDecalMap>; };

struct Pixel {
    float4 pos : POSITION;
    float4 uv : TEXCOORD0;
    float4 normal : TEXCOORD1;
    float4 eye : TEXCOORD2;
    float3 world : TEXCOORD3;
    float2 damage : TEXCOORD4;
    float2 zw : TEXCOORD5;
    float2 lmUV : TEXCOORD6;
    ENV_FIELDS
};
Pixel mainVS(Vertex v) {
    Pixel o;
    float3 wn;
    float3 p = transform(v,wn,o.damage/*FIBRE_ARG*/);
    o.damage.x *= g_hDecalDamageScale;
    o.world = p + g_ObjectToWorld[3].xyz;
    o.pos = mul(float4(p,1),g_mtxWorldRotationToScreen);
    o.zw = o.pos.zw;
    float3 vv = s_CamPos-o.world;
    o.eye = float4(vv,saturate(saturate(o.pos.w*s_FogParams.x-s_FogParams.y)*s_FogParams.z));
    o.normal = float4(wn,v.pos.w/4096);
    o.uv = v.uv;
    o.lmUV = o.world.xz*g_vLightMapOffsetScale.xy+g_vLightMapOffsetScale.zw;
    ENV_VERTEX
    return o;
}

// GPCH 29 ExtractData_PS and DirtinessDecalMapping. DSF's UV1 stays
// independent of the Forza texture and participates even on a clean pass.
float wear(Pixel i, inout float3 A) {
    float4 mark = tex2D(g_samDecalNormalMap,i.uv.zw);
    float s = i.damage.y;
    float mask = min(saturate(mark.b + max(s,1) - 1),s >= 1 ? 1 : saturate(mark.a+s));
    float shift = 1 + 2*saturate(i.damage.x)*(mark.r-0.5);
    A = lerp(mark.g*lerp(1,shift,mask),A*shift,mask);
    float4 grit = tex2D(g_samDirtinessDecalMap,i.uv.zw);
    float rust = grit.b*g_vecDirtinessDecalControl.y;
    A = lerp(grit.r*float3(0.24763,0.20449,0.15682), A, saturate(g_vecDirtinessDecalControl.z-grit.a));
    A = lerp(A,grit.g*float3(0.08,0.02,0),rust);
    return mask*shift*(1-max(grit.w*g_vecDirtinessDecalControl.w,rust));
}

"""

_DECAL_PS = """
float4 g_vec4TintColour1_Alpha;
// paint.diffuse_peak, ClearDay GPCH 26. The maximum of a dot product
// over unit normals is the length of the combined sunlight and sky axis.
float inkPeak(float3 w) {
    float sky = dot(w,float3(0.4541,0.5171,0.6));
    float hemi = dot(w,float3(0.1474,0.1702,0.2));
    float direct = dot(w,float3(3,2.922901,2.553755));
    float3 sunAxis = normalize(float3(0.25,0.76,-0.60));
    return sky + length(direct*sunAxis + hemi*float3(sunAxis.xy,-sunAxis.z));
}

// paint-re.md section 9. Apply the same uniform diffuse limit to
// filtered ink and pigment before the coat. The shader samples straight
// RGB and coverage separately, so no edge texel needs unpremultiplying.
float inkScale(float3 ink) {
    float p = inkPeak(ink*float3(0.299,0.587,0.114));
    float q = inkPeak(ink*float3(0.2125,0.7154,0.0721));
    const float onset = 0.2 + 0.5, gain = 0.1*6*6, white = 5/1.625;
    if (p <= onset) return 1;
    return min(1,min((1+onset)/p,(white/q + gain*onset/p)/(1+gain)));
}

float4 mainPS(Pixel i) : COLOR0 {
    float4 t = BASE_SAMPLE;
    clip(t.a - g_fAlphaClip);
    float3 N = normalize(i.normal.xyz), E = normalize(i.eye.xyz);
    float edge = 1-saturate(dot(N,E));
    float f = g_fresnelbias + g_OneMinusFresnelbias*pow(max(edge,0.0001),g_fresnelpower);
    float3 paint = g_vec3TintColour2 + f*PAINT_DELTA;
    float3 ink = t.rgb*lerp(g_v4DecalTint.rgb,1,t.a)*g_v4DecalMode.x;
    float e2 = edge*edge;
    float F = saturate(g_v4DecalGloss.w*lerp(g_v4DecalGloss.z,1,e2*e2*edge));
    // Port palette encoding in paint.tint1. Only body* and stripe_badge use
    // StripeColor in place of RGB. The original alpha still controls coverage.
    float4 tint1 = g_vec4TintColour1_Alpha;
    if (g_v4DecalMode.w && tint1.w <= -1)
        ink = float3(tint1.x, tint1.z, -1 - tint1.w);
    bool liveBody = g_v4DecalMode.w && g_fAlphaClip < 0 && g_fresnelpower == 5;
    bool stripe = g_v4DecalMode.w && g_fAlphaClip >= 0;
    // FH1 0x7a3e8 / FM4 0x16600 put body artwork under the live coat.
    // paint.shade already transmits the pigment. Recover the live scalar
    // from clear_coat's reflection units (Normal.xml 0.9 = DSF 1).
    // FH1 0xddabc / FM4 0x3f4f4 give clipped stripe_badge its own coat
    // (CTAB FresnelIndex 1.65, FresnelScalar 1, plus per-car overrides),
    // separate from the underlying live body palette (#806).
    if (liveBody || stripe) {
        float trans = 1 - (stripe ? F : saturate(0.9*g_hCustomReflectionAmount*f));
        ink *= inkScale(ink)*trans;
        if (stripe)
            paint = (g_fresnelpower == 5 ? g_vec3TintColour2 : paint)*trans;
    }
    float3 A = lerp(ink,lerp(paint*g_v4DecalMode.y,ink,t.a),g_v4DecalMode.z);
    float surface = wear(i,A);
    float2 lm = tex2D(g_samLightMap,i.lmUV).xy;
    float amb = (lm.x*0.4+0.6)*i.normal.w;
    float dir = sunlight(i.world,saturate(2*lm.y))*(1+0.66*(i.normal.w-1));
    float3 diffuse = amb*(g_LightAmbVariationColBoundUpper.rgb -
                       dot(N,g_LightAmbVariationDirection.xyz)*g_LightAmbVariationColBoundLower.rgb)
                     + dir*max(0,dot(N,-s_LightDirectionalDirection.xyz))*s_LightDirectionalColour.rgb;
    float s = max(0.0001,dot(E,reflect(s_LightSpecularDirection.xyz,N)));
    float3 sun = dir*s_LightSpecularColour.rgb*surface;
    float shadow = dot(g_vecShadowModifier.xyz,float3(dir,amb,1));
    ENV_SAMPLE
    // GPCH 14/26 paint block (255,198,255), sRGB read, clean green mask.
    float3 coat = 0.5647115*sun*(pow(s,1500)+g_hSecondSpecularIntensity*pow(s,g_hSecondSpecularPower)*A);
    float fr = max(0.025,PAINT_FRESNEL-0.5);
    coat += saturate(env*shadow*g_fTexMul2.z*fr*g_hCustomReflectionAmount*surface*0.5647115);
    float3 base = A*diffuse;
    float3 trim = base + sun*g_v4DecalGloss.x*pow(s,g_v4DecalGloss.y);
    float3 reflected = saturate(env)*shadow*surface;
    trim += reflected*t.rgb*g_v4DecalTint.w;
    float3 rgb = stripe ? base+reflected*F : lerp(lerp(trim,reflected,F),base+coat,g_v4DecalMode.w);
    rgb = lerp(rgb,s_FogColour.rgb,i.eye.w);
    rgb = lerp(rgb,g_vec4FinalTintColour.rgb,g_vec4FinalTintColour.a);
    return float4(clamp(rgb,0,6),1-i.zw.x/i.zw.y);
}
"""


_TRIM_PS = """
float4 g_v4TrimMode, g_v4TrimTint, g_v4TrimGloss, g_v4TrimThread;
float g_fTrimReflection;
texture g_texWeaveMap;
sampler2D g_samWeaveMap = sampler_state { Texture = <g_texWeaveMap>; };

float4 mainPS(Pixel i) : COLOR0 {
    float4 uv = float4(i.uv.xy,0,g_v4TrimTint.w);
    float4 t = BASE_SAMPLE;
    // g_fAlphaClip == 0: fractional alpha-blended coverage (grille1_alpha / grille2_alpha, Forza bucket 0x29).
    // g_fAlphaClip > 0: legacy binary alpha-clip; g_fAlphaClip < 0: opaque trim.
    clip(g_fAlphaClip > 0 ? t.a - g_fAlphaClip : 1);
    float3 N = normalize(i.normal.xyz), E = normalize(i.eye.xyz);
    float3 A = g_v4TrimTint.rgb * lerp(1,t.rgb,g_v4TrimMode.x)*lerp(1,t.a,g_v4TrimMode.y);
    float3 D = A, bump = N;
    if (g_v4TrimMode.w > 0) {
        float3 T = i.fibre, B = cross(T,i.normal.xyz);
        float3 strand = t.a < 0.5 ? B : T;
        D = lerp(A,g_v4TrimThread.rgb,saturate(0.5+0.5*dot(E,strand)));
        float2 xy = tex2Dbias(g_samWeaveMap,uv).ag*2-1;
        bump = normalize(i.normal.xyz*sqrt(saturate(1-dot(xy,xy))) - T*xy.x + B*xy.y);
    }
    float3 delta = D-A;
    float surface = wear(i,A);
    D = A + delta*surface;
    float2 lm = tex2D(g_samLightMap,i.lmUV).xy;
    float amb = (lm.x*0.4+0.6)*i.normal.w;
    float dir = sunlight(i.world,saturate(2*lm.y))*(1+0.66*(i.normal.w-1));
    float3 ambient = amb*(g_LightAmbVariationColBoundUpper.rgb -
                          dot(N,g_LightAmbVariationDirection.xyz)*g_LightAmbVariationColBoundLower.rgb);
    float3 direct = dir*max(0,dot(bump,-s_LightDirectionalDirection.xyz))*s_LightDirectionalColour.rgb;
    float s = saturate(dot(E,reflect(s_LightSpecularDirection.xyz,bump)));
    float3 specular = dir*s_LightSpecularColour.rgb*surface*g_v4TrimGloss.rgb*pow(s,g_v4TrimGloss.w);
    float3 lit = A*ambient + D*direct*(1-g_v4TrimMode.z) + specular;
    ENV_SAMPLE
    float shadow = dot(g_vecShadowModifier.xyz,float3(dir,amb,1));
    float F = saturate(g_fTrimReflection*lerp(g_v4TrimThread.w,1,pow(1-saturate(dot(N,E)),5)));
    float3 rgb = lerp(lit,saturate(env)*shadow*surface,F);
    rgb = lerp(rgb,s_FogColour.rgb,i.eye.w);
    rgb = lerp(rgb,g_vec4FinalTintColour.rgb,g_vec4FinalTintColour.a);
    return float4(clamp(rgb,0,6), g_fAlphaClip == 0 ? t.a : 1-i.zw.x/i.zw.y);
}
"""


# Kind-1 tangent-space normal-mapped emboss shader (research/fh4-badges.md, #1313 Cat 1).
# Reuses GPVD_STANDARD stride 32: kind 1 never runs crush morphing (g_fDamageEnabled = 0),
# so s12.xyzw (TEXCOORD4) carries the DSF-space unit tangent T.xyz and handedness (+/-1).
# Applies g_PanelTransforms to pos, N, and T (rotating with steering wheel) and evaluates
# exact FH4 PSO (int_ch1_normdiffuseopacityCarLightScenario.pc.pso L135-153) N_bump across
# all four DSF GPCH 169 / FORZA_Decal_LOD1 lighting terms.
_EMBOSS_LOD1 = (
    """
float4 g_PanelTransforms[96];
float4x4 g_ObjectToWorld, g_mtxWorldRotationToScreen, g_WorldToCam;
float g_fDamageEnabled, g_fAlphaClip, g_fNormalScale;
float3 s_CamPos;
float4 g_vLightMapOffsetScale, s_FogParams, s_FogColour, g_vec4FinalTintColour;
float4 g_LightAmbVariationDirection, g_LightAmbVariationColBoundUpper, g_LightAmbVariationColBoundLower;
float4 s_LightDirectionalColour, s_LightDirectionalDirection, s_LightSpecularColour, s_LightSpecularDirection;
float4 g_vecShadowModifier, g_vec4ViewportBoundaries;
float g_hCubemapLuminanceBoost;
float4 g_v4EmbossGloss, g_v4EmbossTint;
texture g_texDiffuseMap, g_texNormalMap, g_texLightMap, g_texSphericalEnvMap;
sampler2D g_samDiffuseMap = sampler_state { Texture = <g_texDiffuseMap>; };
sampler2D g_samNormalMap = sampler_state { Texture = <g_texNormalMap>; };
sampler2D g_samLightMap = sampler_state { Texture = <g_texLightMap>; };
sampler2D g_samSphericalEnvMap = sampler_state { Texture = <g_texSphericalEnvMap>; };
"""
    + _PSSM
    + """
struct EmbossVertex {
    float4 pos     : POSITION;
    float4 uv      : TEXCOORD0;
    float4 panel   : TEXCOORD1;
    float4 normal  : NORMAL;
    float4 tangent : TEXCOORD4;
};

struct EmbossPixel {
    float4 pos     : POSITION;
    float4 uv      : TEXCOORD0;
    float4 normal  : TEXCOORD1;
    float4 eye     : TEXCOORD2;
    float3 world   : TEXCOORD3;
    float4 tangent : TEXCOORD4;
    float2 zw      : TEXCOORD5;
    float2 lmUV    : TEXCOORD6;
    float4 vCam    : TEXCOORD7;
};

EmbossPixel mainVS(EmbossVertex v) {
    EmbossPixel o;
    float4 local = float4(v.pos.xyz * 0.000244140625, 1.0);
    float2 a = v.normal.xy * 6.28318548 - 3.14159274;
    float sT, cT, sP, cP;
    sincos(a.y, sT, cT);
    sincos(a.x, sP, cP);
    float3 nObj = float3(sT * sP, cP, cT * sP);
    int j = (int)v.panel.x * 3;
    float4 tx = g_PanelTransforms[j], ty = g_PanelTransforms[j + 1], tz = g_PanelTransforms[j + 2];
    float3 p  = float3(dot(tx, local), dot(ty, local), dot(tz, local));
    float3 wn = float3(dot(tx.xyz, nObj), dot(ty.xyz, nObj), dot(tz.xyz, nObj));
    float3 wt = float3(dot(tx.xyz, v.tangent.xyz), dot(ty.xyz, v.tangent.xyz), dot(tz.xyz, v.tangent.xyz));
    o.world = p + g_ObjectToWorld[3].xyz;
    o.pos = mul(float4(p, 1.0), g_mtxWorldRotationToScreen);
    o.zw = o.pos.zw;
    float3 vv = s_CamPos - o.world;
    float fog = saturate(saturate(o.pos.w * s_FogParams.x - s_FogParams.y) * s_FogParams.z);
    o.eye = float4(vv, fog);
    o.normal = float4(wn, v.pos.w * 0.000244140625);
    o.tangent = float4(wt, v.tangent.w);
    o.uv = v.uv;
    o.lmUV = o.world.xz * g_vLightMapOffsetScale.xy + g_vLightMapOffsetScale.zw;
    o.vCam = float4(mul(vv, (float3x3)g_WorldToCam), saturate(g_WorldToCam[1].z) * 0.5);
    return o;
}

float4 mainPS(EmbossPixel i) : COLOR0 {
    float4 t = tex2D(g_samDiffuseMap, i.uv.xy);
    clip(t.a - g_fAlphaClip);
    float4 nrm = tex2D(g_samNormalMap, i.uv.xy);
    float nx = 2.0 * nrm.a - 1.0;
    float ny = 2.0 * nrm.g - 1.0;
    float nz = sqrt(saturate(1.0 - nx * nx - ny * ny));
    float3 N = normalize(i.normal.xyz);
    float tLenSq = dot(i.tangent.xyz, i.tangent.xyz);
    float3 T = (tLenSq > 1e-12) ? (i.tangent.xyz * rsqrt(tLenSq)) : float3(0.0, 0.0, 0.0);
    float handedness = (i.tangent.w >= 0.0) ? 1.0 : -1.0;
    float3 bRaw = cross(N, T) * handedness;
    float bLenSq = dot(bRaw, bRaw);
    float3 B = (bLenSq > 1e-12) ? (bRaw * rsqrt(bLenSq)) : float3(0.0, 0.0, 0.0);
    float3 rawBump = nz * N + (g_fNormalScale * nx) * T + (g_fNormalScale * -ny) * B;
    float rawLenSq = dot(rawBump, rawBump);
    float3 N_bump = (rawLenSq > 1e-12) ? (rawBump * rsqrt(rawLenSq)) : N;
    float3 E = normalize(i.eye.xyz);
    float2 lm = tex2D(g_samLightMap, i.lmUV).xy;
    float ao = i.normal.w;
    float amb = (lm.x * 0.4 + 0.6) * ao;
    // Match vanilla GPCH 169 (_Interior, PS 92496A8B L346): multiply directional/specular directly by ao.
    float dir = sunlight(i.world, saturate(2.0 * lm.y)) * ao;
    float3 ambient = amb * (g_LightAmbVariationColBoundUpper.rgb
                     + dot(N_bump, -g_LightAmbVariationDirection.xyz) * g_LightAmbVariationColBoundLower.rgb);
    float3 direct = dir * max(0.0, dot(N_bump, -s_LightDirectionalDirection.xyz)) * s_LightDirectionalColour.rgb;
    float s = max(0.0001, dot(E, reflect(s_LightSpecularDirection.xyz, N_bump)));
    float3 spec = dir * s_LightSpecularColour.rgb * g_v4EmbossGloss.x * pow(s, g_v4EmbossGloss.y);
    float3 nc = normalize(mul(N_bump, (float3x3)g_WorldToCam));
    float3 vc = normalize(i.vCam.xyz);
    float3 rc = reflect(-vc, nc);
    float2 euv = rc.xy * 0.5 + 0.5;
    euv.y = (1.0 - euv.y) - i.vCam.w;
    euv = euv * g_vec4ViewportBoundaries.zw + g_vec4ViewportBoundaries.xy;
    float3 env = tex2D(g_samSphericalEnvMap, euv).rgb * g_hCubemapLuminanceBoost;
    float shadow = dot(g_vecShadowModifier.xyz, float3(dir, amb, 1.0));
    float3 reflected = saturate(env) * shadow;
    float3 A = t.rgb * g_v4EmbossTint.rgb;
    float edge = 1.0 - saturate(dot(N_bump, E));
    float e2 = edge * edge;
    float F = saturate(g_v4EmbossGloss.w * lerp(g_v4EmbossGloss.z, 1.0, e2 * e2 * edge));
    float3 lit = A * (ambient + direct) + spec;
    float3 rgb = lerp(lit, reflected, F);
    rgb = lerp(rgb, s_FogColour.rgb, i.eye.w);
    rgb = lerp(rgb, g_vec4FinalTintColour.rgb, g_vec4FinalTintColour.a);
    return float4(clamp(rgb, 0.0, 6.0), 1.0 - i.zw.x / i.zw.y);
}
"""
    + _TECH
)


def _base_source(template: str, name: str, *, multi: bool) -> str:
    """Share all shading and clipping with the original programs, down to the Trim mip bias."""
    trim = name in TRIM_UIDS
    fetch = "tex2Dbias" if trim else "tex2D"
    coords = "uv" if trim else "i.uv" if name == DEPTH else "i.uv.xy"
    sample = f"{fetch}(g_samDiffuseMap,{coords})"
    declarations = ""
    if multi:
        # Driver.exe 0x8993A6..40F subtracts all four lanes. Select the whole RGBA
        # texel before clip, leaving the other three lanes for the live paint.
        declarations = f"float4 {_TINT_DELTA};\n"
        choices = []
        for i, tex in enumerate(BASE_TEXTURES[1:], 1):
            sampler = f"g_samBase{i}"
            declarations += f"texture {tex};\nsampler2D {sampler} = sampler_state {{ Texture = <{tex}>; }};\n"
            choices.append(f"    t = abs(sheet - {i}) < 0.5 ? {fetch}({sampler},uv) : t;\n")
        declarations += (
            f"float4 sampleBase({'float4' if trim else 'float2'} uv) {{\n"
            f"    float sheet = {_TINT_DELTA}.w;\n"
            f"    float4 t = {fetch}(g_samDiffuseMap,uv);\n" + "".join(choices) + "    return t;\n}\n"
        )
        sample = f"sampleBase({coords})"
    return (
        template.replace("/*BASE_SAMPLERS*/", declarations)
        .replace("/*TINT_DELTA*/", "" if multi else f", {_TINT_DELTA}")
        .replace("PAINT_DELTA", _TINT_DELTA + (".xyz" if multi else ""))
        .replace("BASE_SAMPLE", sample)
    )


def sources(env_snippets):
    result = {DEPTH: _DEPTH, EMBOSS_LOD1: _EMBOSS_LOD1}
    for name in (FULL, EXTERIOR, TRIM_FULL, TRIM_EXTERIOR):
        lod1 = name in (EXTERIOR, TRIM_EXTERIOR)
        decl, fields, vertex, sample = env_snippets(lod1=lod1)
        shadows = _PSSM if lod1 else "float sunlight(float3 world, float distant) { return distant; }\n"
        trim = name in TRIM_UIDS
        if trim:
            fields += "float3 fibre : TEXCOORD9;\n"
        pixel = _TRIM_PS if trim else _DECAL_PS
        result[name] = (
            (_TRIM_COMMON if trim else _COMMON)
            + decl
            + shadows
            + (
                (_COLOUR + pixel)
                .replace("/*FIBRE_ARG*/", ", o.fibre" if trim else "")
                .replace("ENV_FIELDS", fields)
                .replace("ENV_VERTEX", vertex)
                .replace("ENV_SAMPLE", sample)
                .replace("PAINT_FRESNEL", "pow(edge,g_hCustomFresnelPower)" if lod1 else "edge")
            )
            + _TECH
        )
    for name, variant in MULTI_BASE_NAMES.items():
        template = result[name]
        result[name] = _base_source(template, name, multi=False)
        result[variant] = _base_source(template, name, multi=True)
    return result


def _emboss_parameters():
    from dsfforza.convert import lamp_shaders as ls

    rec = ls._gppm_rec
    params = [
        rec("g_PanelTransforms", 6, vals_u=(0, 96, 0, 0)),
        rec("g_ObjectToWorld", 3),
        rec("g_mtxWorldRotationToScreen", 3),
        rec("g_WorldToCam", 3),
        rec("g_fDamageEnabled", 1),
        rec("g_fAlphaClip", 1, (-1.0, 0.0, 0.0, 0.0)),
        rec("g_fNormalScale", 1, (1.0, 0.0, 0.0, 0.0)),
        rec("g_hCubemapLuminanceBoost", 1, (1.0, 0.0, 0.0, 0.0)),
        rec("g_shadowReceiveOffset", 1, (-0.002, 0.0, 0.0, 0.0)),
        rec("g_shadowDepthOffset", 1),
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
        rec("g_v4EmbossGloss", 2, (0.03, 24.0, 0.04, 0.0)),
        rec("g_v4EmbossTint", 2, (1.0, 1.0, 1.0, 0.0)),
        rec("g_LightAmbVariationColBoundLower", 2, (0.31, 0.32, 0.38, 1.0)),
        rec("g_LightAmbVariationColBoundUpper", 2, (0.48, 0.56, 0.62, 1.0)),
        rec("g_LightAmbVariationDirection", 2, (-0.25, -0.76, -0.6, 1.0)),
        rec("g_vec4FinalTintColour", 2, (1.0, 1.0, 1.0, 0.0)),
        rec("g_vec4ViewportBoundaries", 2, (0.0, 0.0, 1.0, 1.0)),
        rec("g_vBlendParams", 2, (25.0, 15.0, 40.0, 0.0)),
        rec("g_vDepthBounds_01", 2, (0.0, 1.0, 0.0, 1.0)),
        rec("g_vPSSMSize", 2, (512.0, 512.0, 0.0, 0.0)),
    ]
    columns = ("g_WorldToView", "g_mtxWorldToTexture_0", "g_mtxWorldToLightView_0")
    params.extend(rec(f"{m}_Column{i}", 2) for m in columns for i in range(4))
    textures = {
        "DiffuseMap": "samDiffuseMap",
        "NormalMap": "samNormalMap",
        "LightMap": "samLightMap",
        "SphericalEnvMap": "samSphericalEnvMap",
        "PSSM": "sPSSM",
    }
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
                    address_clamp=tex == "SphericalEnvMap",
                    is_cube=False,
                    mip_linear=tex != "SphericalEnvMap",
                )
            )
    return ls._build_gppm(params)


def _parameters(name, *, multi=False):
    from dsfforza.convert import lamp_shaders as ls

    trim = name in TRIM_UIDS
    lod1 = name in (EXTERIOR, TRIM_EXTERIOR)
    rec = ls._gppm_rec
    params = [
        rec("g_PanelTransforms", 6, vals_u=(0, 96, 0, 0)),
        rec("g_v4PerPanelData", 6, vals_u=(0, 64, 0, 0)),
        rec("g_ObjectToWorld", 3),
        rec("g_fDamageEnabled", 1),
        rec("g_fAlphaClip", 1),
    ]
    textures = {"DiffuseMap": "samDiffuseMap"}
    if multi:
        textures.update({f"Base{i}": f"samBase{i}" for i in range(1, len(BASE_TEXTURES))})
        if name == DEPTH:
            params.append(rec(_TINT_DELTA, 2))
    columns = []
    if name == DEPTH:
        columns = ["g_WorldToView", "g_ViewToProj"]
        params.extend([rec("g_vDepthBounds", 2, (0, 1, 0, 1)), rec("g_vBiasSetting", 2, (1, 1e-5, 0, 0))])
    else:
        params.append(rec("g_mtxWorldRotationToScreen", 3))
        params.extend(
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
                "g_vec3TintColour2",
                _TINT_DELTA,
                "g_vecDirtinessDecalControl",
                "g_vecShadowModifier",
                *(
                    ("g_v4TrimMode", "g_v4TrimGloss", "g_v4TrimTint", "g_v4TrimThread")
                    if trim
                    else ("g_v4DecalMode", "g_v4DecalGloss", "g_v4DecalTint", "g_vec4TintColour1_Alpha")
                ),
            )
        )
        # GPCH 29 GPPM defaults. Vehicle palette and world parameters override them at draw.
        params.extend(
            [
                rec("g_LightAmbVariationColBoundLower", 2, (0.31, 0.32, 0.38, 1)),
                rec("g_LightAmbVariationColBoundUpper", 2, (0.48, 0.56, 0.62, 1)),
                rec("g_LightAmbVariationDirection", 2, (-0.25, -0.76, -0.6, 1)),
                rec("g_vec4FinalTintColour", 2, (1, 1, 1, 0)),
                rec("g_fTexMul2", 2, (1, 1, 1, 0)),
            ]
        )
        params.extend(
            rec(n, 1, (v, 0, 0, 0))
            for n, v in (
                ("g_hCustomReflectionAmount", 1),
                ("g_hSecondSpecularIntensity", 1),
                ("g_hSecondSpecularPower", 3),
                ("g_hCubemapLuminanceBoost", 1 if lod1 else 1.2),
                ("g_fresnelbias", 0.07),
                ("g_OneMinusFresnelbias", 0.93),
                ("g_fresnelpower", 1.7),
                ("g_hDecalDamageScale", 0),
            )
        )
        textures.update({t: "sam" + t for t in ("LightMap", "DecalNormalMap", "DirtinessDecalMap")})
        if trim:
            params.append(rec("g_fTrimReflection", 1))
            textures["WeaveMap"] = "samWeaveMap"
        if lod1:
            columns = ["g_WorldToView", "g_mtxWorldToTexture_0", "g_mtxWorldToLightView_0"]
            textures.update(SphericalEnvMap="samSphericalEnvMap", PSSM="sPSSM")
            params.extend(
                [
                    rec("g_WorldToCam", 3),
                    rec("g_vec4ViewportBoundaries", 2, (0, 0, 1, 1)),
                    rec("g_hCustomFresnelPower", 1, (1, 0, 0, 0)),
                    rec("g_shadowReceiveOffset", 1, (-0.002, 0, 0, 0)),
                    rec("g_shadowDepthOffset", 1),
                    rec("g_vBlendParams", 2, (25, 15, 40, 0)),
                    rec("g_vDepthBounds_01", 2, (0, 1, 0, 1)),
                    rec("g_vPSSMSize", 2, (512, 512, 0, 0)),
                ]
            )
        else:
            textures["CubeMap"] = "samCubeMap"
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


def gpchs(shaders_dir):
    from dsfforza.convert import lamp_shaders as ls

    parameters = {name: _parameters(name) for name in (*UIDS, *TRIM_UIDS)}
    parameters[EMBOSS_LOD1] = _emboss_parameters()
    parameters.update({variant: _parameters(name, multi=True) for name, variant in MULTI_BASE_NAMES.items()})
    return {
        name: (
            uid,
            ls._build_gpch_entry(
                uid,
                ls.GPVD_STANDARD,
                parameters[name],
                ls.load_gpus(name, shaders_dir),
                struct.unpack_from("<I", uid)[0],
            ),
        )
        for name, uid in (UIDS | TRIM_UIDS | EMBOSS_UIDS | MULTI_BASE_UIDS).items()
    }
