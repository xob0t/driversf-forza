"""Native DSF digital dials with live Anark opacity tracks (research/cockpit.md)."""

from __future__ import annotations

import struct

from dsfforza.convert import HD_ATLAS_SIZE

NAME = "FORZA_Dashboard"
UID = struct.pack("<II", 0xF024A060, 100)
# Keep the 512 shader for existing packages. The record layout is unchanged,
# but samplers address half-blocks and tiles relative to the physical DDS size.
SIZE = 512
HD_SIZE = HD_ATLAS_SIZE[0]
HD_NAME = "FORZA_Dashboard2K"
HD_UID = struct.pack("<II", 0xF024A061, 100)
# Distinct UIDs for monotonic reveal-threshold wipe layers (byte 61 == 128) so
# older ASIs and pre-existing archives never misinterpret wipe layers as v1/v2.
WIPE_NAME = "FORZA_DashboardWipe"
WIPE_UID = struct.pack("<II", 0xF024A062, 100)
WIPE_HD_NAME = "FORZA_DashboardWipe2K"
WIPE_HD_UID = struct.pack("<II", 0xF024A063, 100)
CAPABILITIES = {
    UID: "archive.dash_shaders_v1",
    HD_UID: "archive.dash_shaders_v2",
    WIPE_UID: "archive.dash_shaders_v3",
    WIPE_HD_UID: "archive.dash_shaders_v3",
}
SHADERS = {NAME: UID, HD_NAME: HD_UID, WIPE_NAME: WIPE_UID, WIPE_HD_NAME: WIPE_HD_UID}
# Volt GPCH 163 (colour). Both it and GPCH 157 (depth) use position.xyz only.
VOLT = bytes.fromhex("d1a1ec7a64000000")
GPVD = struct.pack("<9I", 2, 0, 4, 1, 0x814ED7A2, 8, 4, 8, 0x75FAD367)

_SOURCE = """
float4x4 g_ObjectToWorld;
float4x4 s_WorldToScreen;
float g_fDigiData[28];
texture g_texDiffuseMap;
sampler2D g_samDiffuseMap = sampler_state { Texture = <g_texDiffuseMap>; };

struct VS_OUT {
    float4 pos : POSITION;
    float4 uv : TEXCOORD0;
    float4 track : TEXCOORD1;
#if @SIZE@ == 2048
    float4 bounds : TEXCOORD2;
#endif
    float2 depth : TEXCOORD15;
};

VS_OUT mainVS(float4 pos : POSITION, float4 digi : TEXCOORD0) {
    VS_OUT o;
    float3 world = mul(float4(pos.xyz / 4096, 1), g_ObjectToWorld).xyz;
    o.pos = mul(float4(world, 1), s_WorldToScreen);
    o.depth = o.pos.zw;
    o.uv = digi;
    // A digit crossed by a light uses the range above 128*128 to
    // carry both the strip channel and layer count (see _position_w).
    float code = -pos.w;
    float pair = code - 16385;
    float digit = floor(pair / 128);
    float channel = pair >= 0 ? digit : (digi.z - 1) * 4 + digi.w;
    if (pos.w >= 0 || pair >= 0) o.uv.y += g_fDigiData[(int)clamp(channel, 0, 27)];
    if (pair >= 0) code = 1 + 128 * (pair - 128 * digit);
    if (pos.w < 0) o.uv.zw += float2(640,360); // half of the 1280x720 Anark presentation
    o.track = float4(code, g_fDigiData[0] / 0.45, g_fDigiData[18], g_fDigiData[19]);
#if @SIZE@ == 2048
    // Positive w below 4096 is the atlas cell width. Static channel
    // 16 carries height, speed and tach carry the column's left edge.
    float edge = frac(digi.w);
    float width = pos.w / @SIZE@;
    float pitch = digi.z >= 4 ? 23.0/512 : 23.0/256;
    float start = digi.z == 4 ? 0.5 * fmod(floor(digi.w), 2) : 0;
    float row = start + (o.uv.y - digi.y);
    // CELL_MARGIN on each side, then clamp to texel centres.
    o.bounds = digi.z == 5 && digi.w < 1 ? float4(0,0,width,edge == 0 ? 1 : edge)
        : float4(edge,row,edge+width,row+pitch) + float4(2,2,-2,-2)/@SIZE@;
    o.bounds += float4(0.5,0.5,-0.5,-0.5)/@SIZE@;
#endif
    return o;
}

// One byte at the centre of a constant half BC3 alpha block. sRGB applies
// only to RGB. Two elements per block row; 64 bytes per slide (Slide.pack).
float field(float2 address, float i) {
    return tex2D(g_samDiffuseMap, (address + float2(i,0)) / float2(@HALF_WIDTH@,@BLOCK_ROWS@), float2(0,0), float2(0,0)).a;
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
            float s = t1 > t0 ? saturate((t-t0) / (t1-t0)) : (t > t0 ? 1 : 0);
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
#if @SIZE@ == 2048
    // Take derivatives before divergent flow. A 4x4 midpoint quadrature
    // integrates the screen pixel in linear light, within this cell only.
    float4 dx = ddx(i.uv), dy = ddy(i.uv);
    [branch] if (i.track.x < 0 && i.track.x > -@SIZE@-0.5
            && max(dot(dx.xy,dx.xy), dot(dy.xy,dy.xy)) > 1.0/(@SIZE@*@SIZE@)) {
        rgb = 0;
        [loop] for (int s = 0; s < 16; ++s) {
            float2 d = float2(frac(s*0.25),floor(s*0.25)*0.25) - 0.375;
            float2 uv = clamp(i.uv.xy + dx.xy*d.x + dy.xy*d.y, i.bounds.xy, i.bounds.zw);
            rgb += tex2Dlod(g_samDiffuseMap,float4(uv,0,0)).rgb / 16;
        }
    }
    float3 base = rgb;
    float coverage = 1;
    // Equivalent axis-aligned pixel with the same per-axis variance.
    float2 extent = sqrt(dx.zw*dx.zw + dy.zw*dy.zw);
#endif
    [branch] if (i.track.x > 0) {
        // Confirmed-static (#813): Forza Anark FixedFunction PS (FM4 0x820db328,
        // FH1 0x82185bb8) exports E = sqrt(linear) into 8-bit unsigned EDRAM
        // (COLOR_FORMAT_8_8_8_8, 0x18280186), Resolve copies verbatim into
        // DigitalGaugeTexture, and cockpit_digital_gauge PS squares RGB (L = E^2).
        // Base artwork stores linear_to_srgb(E^2) under D3DSAMP_SRGBTEXTURE = 1,
        // so sqrt(L) recovers Forza's EDRAM register and squaring exits back to linear.
        rgb = sqrt(max(rgb, 0));
        float last = floor((i.track.x - 0.5) / 128);
        float first = i.track.x - 1 - 128*last;
        [loop] for (int n = 0; n < last-first+0.5; ++n) {
            float j = floor(first+0.5)+n;
            float2 a = float2(256*frac(j*0.5)+0.5, floor(j*0.5)+0.5);
            float2 lo = float2(word(a,52), word(a,56));
            float2 hi = float2(word(a,54), word(a,58));
            float2 st = (i.uv.zw-lo)/(hi-lo);
            bool hit = all(st >= 0) && all(st < 1);
#if @SIZE@ == 2048
            // Only a single isolated model with a guard can take this path.
            // Integrate the clipped rectangle, fetch at its centroid.
            [branch] if (last-first < 0.5 && field(a,60) > 0 && all(extent > 0)) {
                float2 l = max(lo,i.uv.zw - extent*0.5);
                float2 h = min(hi,i.uv.zw + extent*0.5);
                float2 fraction = saturate((h-l)/extent);
                coverage = fraction.x*fraction.y;
                st = ((l+h)*0.5-lo)/(hi-lo);
                hit = coverage > 0;
            }
#endif
            [branch] if (hit) {
                float2 uv0 = float2(word(a,116), word(a,120));
                float2 uv1 = float2(word(a,118), word(a,122));
                float4 on = tex2Dlod(g_samDiffuseMap, float4(lerp(uv0,uv1,st)/@SIZE@,0,0));
                // Byte 61 flags FM4 opacity tracks: FM4 FixedFunction PS (0x820db328)
                // squares oC0.w = (tex.a * op)^2; tex.a^2 is baked into on.a.
                float op = opacity(i.track, a);
                if (field(a, 61) > 0) op *= op;
                // Premultiplied before BC3 encoding and bilinear filtering.
                rgb += (min(on.rgb, on.a) - rgb * on.a) * op;
            }
        }
        rgb = saturate(rgb);
        rgb *= rgb;
#if @SIZE@ == 2048
        rgb = lerp(base,rgb,coverage);
#endif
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


_BASE_BLEND = """                // Byte 61 flags FM4 opacity tracks: FM4 FixedFunction PS (0x820db328)
                // squares oC0.w = (tex.a * op)^2; tex.a^2 is baked into on.a.
                float op = opacity(i.track, a);
                if (field(a, 61) > 0) op *= op;
                // Premultiplied before BC3 encoding and bilinear filtering.
                rgb += (min(on.rgb, on.a) - rgb * on.a) * op;"""

_WIPE_BLEND = """                // Byte 61 selects the layer blend mode:
                //   0   (< 0.25): linear opacity / colour-ramp (FH1, colour ramps, FH4).
                //   128 (0.25..0.75): monotonic reveal-threshold wipe; on.rgb stores
                //     sRGB(E_full^2) matching base and on.a stores threshold in 1..253/255
                //     (255/255 = static/never-lit).
                //   255 (> 0.75): FM4 opacity tracks; FM4 FixedFunction PS (0x820db328)
                //     squares oC0.w = (tex.a * op)^2 (tex.a^2 is baked into on.a).
                float mode = field(a, 61);
                [branch] if (mode > 0.25 && mode < 0.75) {
                    float p = saturate(i.track.w / max(1, word(a, 62))) * (253.0 / 255.0);
                    float w = saturate((p - on.a) * 255.0 + 1.0);
                    rgb += (sqrt(max(on.rgb, 0)) - rgb) * w;
                } else {
                    float op = opacity(i.track, a);
                    if (mode > 0.75) op *= op;
                    // Premultiplied before BC3 encoding and bilinear filtering.
                    rgb += (min(on.rgb, on.a) - rgb * on.a) * op;
                }"""


def source(size: int, *, wipe: bool = False) -> str:
    src = _SOURCE.replace(_BASE_BLEND, _WIPE_BLEND, 1) if wipe else _SOURCE
    return (
        src.replace("@HALF_WIDTH@", str(size // 2)).replace("@BLOCK_ROWS@", str(size // 4)).replace("@SIZE@", str(size))
    )


def gpch(shaders_dir, name):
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
    uid = SHADERS[name]
    return ls._build_gpch_entry(
        uid, GPVD, ls._build_gppm(params), ls.load_gpus(name, shaders_dir), struct.unpack_from("<I", uid)[0]
    )


def bind(stream, material, size, *, wipe: bool = False):
    """Change only the two Volt colour passes on the port's private material."""
    from dsfforza.formats import chnk

    uid = ({SIZE: WIPE_UID, HD_SIZE: WIPE_HD_UID} if wipe else {SIZE: UID, HD_SIZE: HD_UID})[size]
    for marc in material.children:
        if marc.tag == "MARC":
            header = chnk.child(marc, "MARH")
            data = chnk.leaf_bytes(stream, header)
            if data[16:24] == VOLT:
                header.payload = data[:16] + uid + data[24:]
