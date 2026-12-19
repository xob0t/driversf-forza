"""Native DSF digital dials with live Anark opacity tracks (research/cockpit.md)."""

from __future__ import annotations

import struct

NAME = "FORZA_Dashboard"
UID = struct.pack("<II", 0xF024A060, 100)
CAPABILITY = "archive.dash_shaders_v1"
# Volt GPCH 163 (colour). Both it and GPCH 157 (depth) use position.xyz only.
VOLT = bytes.fromhex("d1a1ec7a64000000")
GPVD = struct.pack("<9I", 2, 0, 4, 1, 0x814ED7A2, 8, 4, 8, 0x75FAD367)

FX = """
float4x4 g_ObjectToWorld;
float4x4 s_WorldToScreen;
float g_fDigiData[28];
texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state { Texture = <g_texDiffuseMap>; };

struct VS_OUT {
    float4 pos : POSITION;
    float4 uv : TEXCOORD0;
    float4 track : TEXCOORD1;
    float2 depth : TEXCOORD15;
};

VS_OUT mainVS(float4 pos : POSITION, float4 digi : TEXCOORD0) {
    VS_OUT o;
    float3 world = mul(float4(pos.xyz / 4096, 1), g_ObjectToWorld).xyz;
    o.pos = mul(float4(world, 1), s_WorldToScreen);
    o.depth = o.pos.zw;
    o.uv = digi;
    // Negative position.w names an opacity track. All other vertices retain
    // GPCH 163's v translation (including static artwork, id 5 component 0).
    int channel = (int)clamp((digi.z - 1) * 4 + digi.w, 0, 27);
    if (pos.w >= 0) o.uv.y += g_fDigiData[channel];
    o.track = float4(-pos.w, g_fDigiData[0] / 0.45, g_fDigiData[18], g_fDigiData[19]);
    return o;
}

// One byte at the centre of a constant half BC3 alpha block. sRGB applies
// only to RGB. Two elements per block row; 64 bytes per slide (Slide.pack).
float field(float2 address, float i) {
    return tex2D(g_samDiffuseMap, (address + float2(i,0)) / float2(256,128), float2(0,0), float2(0,0)).a;
}

float word(float2 address, float i) {
    return floor(0.5 + 255 * (field(address, i) + 256 * field(address, i+1)));
}

float opacity(float4 track, float2 address) {
    // For a tach the end of the PROGRESS half-row
    // stores TACH_MAX in rpm. Otherwise the slide plays on wall time.
    float tachMax = word(address, 62);
    bool flash = tachMax == 0 && track.y > 1;
    float2 a = address + float2(flash ? 64 : 0, 0);
    float dur = word(a, 0);
    float t = flash ? frac(track.z / dur) * dur : saturate(tachMax > 0 ? track.w / max(1,tachMax) : track.y) * dur;
    float count = floor(0.5 + 255 * field(a, 2));
    float t0 = word(a, 3);
    float v0 = word(a, 5) / 65535;
    [loop] for (int i = 1; i < count; i++) {
        float k = 3 + 8 * i;
        float t1 = word(a, k);
        float v1 = word(a, k+2) / 65535;
        [branch] if (t <= t1) {
            float s = saturate((t-t0) / max(1, t1-t0));
            float r = 1-s;
            v0 = r*r*r*v0 + 3*r*r*s*word(a,k-4)/65535 + 3*r*s*s*word(a,k-2)/65535 + s*s*s*v1;
            break;
        }
        t0 = t1;
        v0 = v1;
    }
    return v0;
}

float4 mainPS(VS_OUT i) : COLOR0 {
    float3 rgb = tex2D(g_samDiffuseMap, i.uv.xy).rgb;
    [branch] if (i.track.x > 0) {
        float last = floor((i.track.x - 0.5) / 128);
        float first = i.track.x - 1 - 128*last;
        [loop] for (int n = 0; n < last-first+0.5; ++n) {
            float j = floor(first+0.5)+n;
            float2 a = float2(256*frac(j*0.5)+0.5, floor(j*0.5)+0.5);
            float2 lo = float2(word(a,52), word(a,56));
            float2 hi = float2(word(a,54), word(a,58));
            float2 st = (i.uv.zw-lo)/(hi-lo);
            [branch] if (all(st >= 0) && all(st < 1)) {
                float2 uv0 = float2(word(a,116), word(a,120));
                float2 uv1 = float2(word(a,118), word(a,122));
                float4 on = tex2Dlod(g_samDiffuseMap, float4(lerp(uv0,uv1,st)/512,0,0));
                rgb = lerp(rgb, on.rgb, on.a*opacity(i.track,a));
            }
        }
    }
    return float4(rgb, 1 - i.depth.x / i.depth.y);
}
technique Tech {
    pass P0 {
        VertexShader = compile vs_3_0 mainVS();
        PixelShader = compile ps_3_0 mainPS();
    }
}
"""


def gpch(shaders_dir):
    from dsfforza.convert import lamp_shaders as ls

    rec = ls._gppm_rec
    params = [
        rec("g_samDiffuseMap", 8),
        rec("g_ObjectToWorld", 3),
        rec("g_fDigiData", 5, vals_u=(0, 28, 0, 0)),
        rec("s_WorldToScreen", 3),
        rec("g_texDiffuseMap", 12, vals_u=(ls.dsf_crc32("g_samDiffuseMap"), 0, 0, 0)),
        *ls._ss_recs("g_texDiffuseMap", address_clamp=False),
    ]
    return ls._build_gpch_entry(
        UID, GPVD, ls._build_gppm(params), ls.load_gpus(NAME, shaders_dir), struct.unpack_from("<I", UID)[0]
    )


def bind(stream, material):
    """Change only the two Volt colour passes on the port's private material."""
    from dsfforza.formats import chnk

    for marc in material.children:
        if marc.tag == "MARC":
            header = chnk.child(marc, "MARH")
            data = chnk.leaf_bytes(stream, header)
            if data[16:24] == VOLT:
                header.payload = data[:16] + UID + data[24:]
