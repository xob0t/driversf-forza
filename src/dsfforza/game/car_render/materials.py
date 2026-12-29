"""Decode vehicle MARPs and bind the corresponding DSF and lamp materials."""

from __future__ import annotations

import struct

from dsfforza.convert.dsf_common import TYRE_UIDS, WHEEL_BLUR_UIDS
from dsfforza.formats.vehicle_mesh import child
from dsfforza.game.car_render.model import (
    CHROME_UIDS,
    GLASS_UIDS,
    INTERIOR_GLASS_UIDS,
    OPAQUE_OPTICS_KINDS,
    OPTICS_KINDS,
    PAINT_KINDS,
    PAINT_UIDS,
    TRIM_UIDS,
    Emboss,
    Material,
    Optics,
    Shading,
)

# DSF programs' sun specular per unit of g_hSpecularIntensity (and of the fixed terms of
# the shared programs), in this renderer's light. harness/forza_render.FORZA_SPECULAR is
# this times dsf_materials.GLOSS_SPECULAR_SCALE, so a converted gloss trim draws as its
# Forza technique does (research/render-compare.md, "Shading").
DSF_SPECULAR = 25.0

# The paint program (GPCH 14 / 26, GLOBAL_Chassis(_LOD1); research/paint-re.md, "The pixel
# shader"): the sun glint's power, the reflection's Fresnel floor and bias, its multiplier
# (g_fTexMul2.z: ClearDay's vehEnvmapmultiplier), and the paint block's green sRGB-decoded
# (198 / 255), the specular and reflection mask where the texel isn't the shared atlas's
# (the Forza reference).
PAINT_SPECULAR_POWER = 1500.0
PAINT_FRESNEL_MIN, PAINT_FRESNEL_BIAS = 0.025, -0.5
PAINT_ENV_MULTIPLIER = 3.0
PAINT_SPEC_MASK = 0.565


def _marp_params(
    stream, maco
) -> tuple[dict[str, float], dict[str, tuple[float, float, float, float]], dict[str, bytes]]:
    """A MACO's float (type 1), float4 (type 3), and texture UID (type 9) parameters."""
    from dsfforza.convert import dsf_materials as dm

    floats: dict[str, float] = {}
    vec4s: dict[str, tuple[float, float, float, float]] = {}
    tex_uids: dict[str, bytes] = {}
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        for p in marc.children:
            if p.tag != "MARP":
                continue
            param = dm.parse_marp(dm.current(stream, p))
            if param.type == 1 and param.name not in floats:
                floats[param.name] = struct.unpack_from("<f", param.value)[0]
            elif param.type == 3 and param.name not in vec4s and len(param.value) >= 16:
                vec4s[param.name] = struct.unpack_from("<4f", param.value)
            elif param.type == 9 and param.name not in tex_uids and len(param.value) >= 8:
                tex_uids[param.name] = param.value[:8]
    return floats, vec4s, tex_uids


def _chassis_culls_backfaces(stream, maco) -> bool:
    """Require the local chassis MACO's colour passes to agree, independently of shadow state."""
    from dsfforza.convert import decal_shaders, dsf_materials, lamp_shaders

    # Driver.exe 1.04 restores rs_cullmode 2 (D3DCULL_CW) at 0x00BBC491.
    # A type-11 MARP overrides it per pass (LUT 0x00E98600, research/render-compare.md).
    seen = set()
    for marc in maco.children:
        if marc.tag != "MARC":
            continue
        header = child(marc, "MARH", None)
        if header is None:
            return False
        technique = int.from_bytes(dsf_materials.current(stream, header)[:4], "little")
        if technique in (decal_shaders.DAMAGED_DEPTH, decal_shaders.CLEAN_DEPTH):
            continue
        if technique not in lamp_shaders.COLOUR_PASSES or technique in seen:
            return False
        seen.add(technique)
        for p in marc.children:
            if p.tag != "MARP":
                continue
            param = dsf_materials.parse_marp(dsf_materials.current(stream, p))
            # Only the default solid state or an explicit CW override is verified here.
            if param.name == "rs_cullmode":
                if param.type != 11 or struct.unpack_from("<I", param.value, 4)[0] != lamp_shaders.RS_CULL_CW:
                    return False
            elif param.type == 11:
                return False
    return seen == lamp_shaders.COLOUR_PASSES


def _optics_from_info(info: dict) -> tuple[str, Optics] | None:
    """Decode (kind, Optics) for a native FORZA_* lamp optics MACO, else None."""
    params = info.get("params", ())
    vec4s = info.get("vec4s", {})
    floats = info.get("floats", {})
    if "g_v4LensFilterScale" in params:
        s = vec4s.get("g_v4LensFilterScale", (1.0, 1.0, 1.0, 0.0))
        b = vec4s.get("g_v4LensFilterBias", (0.0, 0.0, 0.0, 0.0))
        return "optics_mul", Optics("mul", scale=(s[0], s[1], s[2]), bias=(b[0], b[1], b[2]))
    if "g_v4LensFresnel" in params:
        fr = vec4s.get("g_v4LensFresnel", (0.1, 0.4, 1.0, 5.0))
        glow = vec4s.get("g_v4GlowColor", (0.0,) * 4)
        run = vec4s.get("g_v4GlowRunColor", (0.0,) * 4)
        return "optics_refl", Optics(
            "refl",
            glow_color=glow[:3],
            inv_slot_scale=glow[3],
            glow_run_color=run[:3],
            run_lvl=run[3],
            direct=fr[0],
            glancing=fr[1],
            fresnel_scale=fr[2],
            fresnel_power=fr[3],
            fresnel_bias_a=floats.get("g_fLensFresnelBiasA", 0.0),
        )
    if "g_v4BackingGlass" in params:
        pbr = vec4s.get("g_v4FH4Backing")
        bg = vec4s.get("g_v4BackingGlass", (1.0, 1.0, 1.0, 0.3))
        ba = vec4s.get("g_v4BackingAmbient", (0.1, 0.1, 0.1, 0.9))
        bf = vec4s.get("g_v4BackingFresnel", (0.06, 1.0, 0.3, 0.0))
        fl = vec4s.get("g_v4BackingFlags", (0.0, 0.0, 0.0, 0.0))
        gc = vec4s.get("g_v4GlowColor", (0.0, 0.0, 0.0, 0.0))
        gr = vec4s.get("g_v4GlowRunColor", (0.0, 0.0, 0.0, 0.0))
        is_trans = "g_v4GlassAlpha" in params
        ga = vec4s.get("g_v4GlassAlpha", (1.0, 1.0, 0.0, 0.0)) if is_trans else (1.0, 1.0, 0.0, 0.0)
        kind = "optics_glass" if is_trans else "optics_backing"
        mode = "lamp_glass" if is_trans else "backing"
        return kind, Optics(
            mode,
            glass_color=(float(bg[0]), float(bg[1]), float(bg[2]), float(ga[0])),
            paint_scale=float(bg[3]),
            max_opacity=float(ga[1]),
            f0=float(bf[0]),
            fresnel_scalar=float(bf[1]),
            env_dampner=float(bf[2]),
            is_lamp_glass=bf[3] >= 0.5,
            ambient_color=(float(ba[0]), float(ba[1]), float(ba[2])),
            cube_scale=float(ba[3]),
            fh4_pbr=(bool(pbr[0]), pbr[1]) if pbr is not None else None,
            is_fm4=fl[0] >= 0.5,
            mask_mode=int(round(float(fl[1]))),
            inv_slot_scale=float(fl[2]),
            glow_color=(float(gc[0]), float(gc[1]), float(gc[2])),
            glow_run_color=(float(gr[0]), float(gr[1]), float(gr[2])),
            run_lvl=float(gr[3]),
        )
    if "g_v4CoverGlassColor" in params:
        gc = vec4s.get("g_v4CoverGlassColor", (0.01, 0.01, 0.01, 0.3))
        cp = vec4s.get("g_v4CoverParams", (1.0, 1.0, 0.3141, 0.6))
        cf = vec4s.get("g_v4CoverFlags", (0.0, 0.0, 0.0, 0.0))
        sc = vec4s.get("g_v4CoverSpecColor", (1.0, 1.0, 1.0, 0.0))
        has_v3 = "g_v4CoverEmitParams" in params
        has_v4 = "g_v4CoverSlotL" in params
        ep = vec4s.get("g_v4CoverEmitParams", (0.0, 0.0, 0.0, 0.0)) if has_v3 else (0.0, 0.0, 0.0, 0.0)
        eu = vec4s.get("g_v4CoverEmitUv", (1.0, 1.0, 0.0, 0.0)) if has_v3 else (1.0, 1.0, 0.0, 0.0)
        sl = vec4s.get("g_v4CoverSlotL", (0.0, 0.0, 0.0, 0.0))
        sr = vec4s.get("g_v4CoverSlotR", (0.0, 0.0, 0.0, 0.0))
        iv = vec4s.get("g_v4CoverInvScale", (0.0, 0.0, 0.0, 0.0))
        c0 = vec4s.get("g_v4CoverCol0", (0.0, 0.0, 0.0, 0.0))
        c0r = vec4s.get("g_v4CoverCol0Run", (0.0, 0.0, 0.0, 0.0))
        c1 = vec4s.get("g_v4CoverCol1", (0.0, 0.0, 0.0, 0.0))
        c2 = vec4s.get("g_v4CoverCol2", (0.0, 0.0, 0.0, 0.0))
        c3 = vec4s.get("g_v4CoverCol3", (0.0, 0.0, 0.0, 0.0))
        return "optics_cover", Optics(
            "cover",
            glass_color=gc,
            paint_scale=cp[0],
            max_opacity=cp[1],
            f0=cp[2],
            fresnel_scalar=cp[3],
            is_textured=cf[0] >= 0.5,
            spec_power=max(0.0, floats.get("g_hSpecularPower", 50.0)),
            spec_intensity=max(0.0, floats.get("g_hSpecularIntensity", 0.0)),
            spec_color=(sc[0], sc[1], sc[2]),
            env_dampner=float(cf[1]) if has_v3 else 1.0,
            emit_max=max(0.0, float(ep[0])),
            emit_mid_z=float(ep[1]),
            emit_uv=(float(eu[0]), float(eu[1]), float(eu[2]), float(eu[3])),
            cover_v4=has_v4,
            cover_slot_l=tuple(float(x) for x in sl),
            cover_slot_r=tuple(float(x) for x in sr),
            cover_inv_scale=tuple(float(x) for x in iv),
            cover_col0=(float(c0[0]), float(c0[1]), float(c0[2])),
            cover_col0_run=(float(c0r[0]), float(c0r[1]), float(c0r[2])),
            cover_run_lvl0=float(c0r[3]),
            cover_col1=(float(c1[0]), float(c1[1]), float(c1[2])),
            cover_col2=(float(c2[0]), float(c2[1]), float(c2[2])),
            cover_col3=(float(c3[0]), float(c3[1]), float(c3[2])),
        )
    return None


def dsf_shading(program: str, params: dict[str, float] | None = None) -> Shading:
    """How a DSF material program lights a texel (research/forza-materials.md, "Gloss":
    the vanilla programs disassembled): light x texel plus

    - trim (GLOBAL_Chassis_Simple): 0.01 x tex.G x (R.V)^7.5, no reflection;
    - chassis (<car>_Chassis, the interior's): 0.03 x tex.a x (R.V)^24;
    - chrome: tex.G x (R.V)^150 + env x tex.G, alike at every angle;
    - tyre: tex.G x (R.V)^30 + env x tex.G x 0.5 x max(0.2, 1 - N.V);
    - lights (<car>_Lights and its gloss copies): g_hSpecularIntensity x
      (R.V)^g_hSpecularPower + env x tex.G x g_hReflectionAmount x Fresnel
      (g_hFresnelPower, g_hReflectionFresnelBias), plus tex.a x the lamp's colour;
    - paint (GLOBAL_Chassis(_LOD1)): the palette entry's own terms (_shade_paint)."""
    if program == "paint":
        return Shading(1.0, 0.0, 0.0, 1.0, DSF_SPECULAR, PAINT_SPECULAR_POWER, True, "g", 1.0, "g", paint=True)
    if program == "trim":
        return Shading(1.0, 0.0, 0.0, 1.0, 0.01 * DSF_SPECULAR, 7.5, True, None, 5.0, "g")
    if program == "chrome":
        return Shading(1.0, 1.0, 1.0, 1.0, DSF_SPECULAR, 150.0, True, "g", 5.0, "g")
    if program == "tyre":
        p = params or {}
        return Shading(1.0, 0.2, float(p.get("g_hReflectionAmount", 0.5)), 1.0, DSF_SPECULAR, 30.0, True, "g", 1.0, "g")
    if program in ("lights", "gloss"):
        p = params or {}
        return Shading(
            1.0,
            float(min(1.0, max(0.0, p.get("g_hReflectionFresnelBias", 0.0)))),
            float(max(0.0, p.get("g_hReflectionAmount", 1.0))),
            1.0,
            float(max(0.0, p.get("g_hSpecularIntensity", 1.0))) * DSF_SPECULAR,
            float(max(1.0, p.get("g_hSpecularPower", 150.0))),
            True,
            "g",
            float(max(0.5, p.get("g_hFresnelPower", 1.0))),
        )
    return Shading(1.0, 0.0, 0.0, 1.0, 0.03 * DSF_SPECULAR, 24.0, True, None, 5.0, "a")  # chassis, interior


_OPTICS_MARP_PARAMS = frozenset(
    {
        "g_v4DecalMode",
        "g_v4TrimMode",
        "g_fNormalScale",
        "g_v4LensFilterScale",
        "g_v4LensFresnel",
        "g_v4CoverGlassColor",
        "g_v4BackingGlass",
    }
)
_GLOBAL_MAT_UIDS = PAINT_UIDS | GLASS_UIDS | INTERIOR_GLASS_UIDS | TRIM_UIDS | TYRE_UIDS | WHEEL_BLUR_UIDS | CHROME_UIDS


def _base_texture_uid(info: dict, index: int) -> bytes:
    """Resolve the draw's diffuse map before rasterization so coverage and lighting agree."""
    from dsfforza.convert.decal_shaders import BASE_TEXTURES

    diffuse = next(iter(info["textures"]))
    if 0 < index < len(BASE_TEXTURES):
        return info.get("tex_uids", {}).get(BASE_TEXTURES[index], diffuse)
    return diffuse


def _configure_vehicle_material(m, uid, info, name, texture_of, car_paint, *, physical):
    if "g_v4TrimMode" in info.get("vec4s", {}):
        from dsfforza.convert import trims

        v = info["vec4s"]
        clip = info["floats"]["g_fAlphaClip"]
        m.name, m.uid, m.program = info["path"], uid, "trim"
        m.kind = "trim_alpha" if clip == 0.0 else "textured"
        m.trim = trims.Surface(
            clip,
            v["g_v4TrimMode"],
            v["g_v4TrimTint"],
            v["g_v4TrimGloss"],
            v["g_v4TrimThread"],
            info["floats"]["g_fTrimReflection"],
            1.0,
        )
        m.alpha_test = clip > 0.0
    elif "g_fNormalScale" in info.get("floats", {}):
        v = info.get("vec4s", {})
        fl = info["floats"]
        clip = fl.get("g_fAlphaClip", -1.0)
        m.name, m.uid, m.program = info["path"], uid, "emboss"
        m.kind = "textured"
        m.emboss = Emboss(
            clip=clip,
            normal_scale=fl["g_fNormalScale"],
            gloss=v.get("g_v4EmbossGloss", (0.03, 24.0, 0.04, 0.0)),
            tint=v.get("g_v4EmbossTint", (1.0, 1.0, 1.0, 0.0)),
        )
        m.alpha_test = clip >= 0.0
    elif "g_v4DecalMode" in info.get("vec4s", {}):
        mode = info["vec4s"]["g_v4DecalMode"]
        tint = info["vec4s"]["g_v4DecalTint"]
        spec, power, f0, scalar = info["vec4s"]["g_v4DecalGloss"]
        m.name, m.uid = info["path"], uid
        m.program = "paint" if mode[3] else "decal"
        m.kind = "textured"
        m.paint = car_paint
        m.scale, m.paint_scale = mode[:2]
        m.paint_blend, m.decal = bool(mode[2]), True
        m.ink_tint, m.cube_tint = tint[:3], tint[3]
        m.alpha_test = info["floats"]["g_fAlphaClip"] >= 0
        m.decal_coat = (f0, scalar)
        if not mode[3]:
            m.shading = Shading(1.0, f0, scalar, 1.0, DSF_SPECULAR * spec, power, True)
        elif physical:
            m.shading = Shading(1.0, f0, scalar, 1.0, 0.0, 1.0, True) if m.alpha_test else dsf_shading("paint")
    elif physical:
        _physical(m, uid, info, name, texture_of)


def _physical(m: Material, uid: bytes, info: dict, name: str, texture_of) -> None:
    """Material m as its DSF program draws it (dsf_shading), in place."""
    if m.kind in OPTICS_KINDS or m.kind in OPAQUE_OPTICS_KINDS:
        m.program = "optics"
        m.name, m.uid = info.get("path", ""), uid
        if m.kind in ("optics_backing", "optics_glass"):
            m.emissive = True
        return
    if m.kind in PAINT_KINDS:
        m.program = "paint"
    elif m.kind == "glass":
        m.program = "glass"
    elif m.kind in ("trim", "tyre", "chrome"):
        m.program = m.kind
        if m.kind == "chrome":
            m.texture, m.packed = texture_of(uid)
    elif uid in WHEEL_BLUR_UIDS:
        m.program = "tyre"
    elif name.startswith("forza_wheelrim_"):
        floats = info.get("floats", {})
        m.program = "chassis" if floats.get("g_hSpecAlphaMask", 0.0) >= 0.5 else "gloss"
    elif name.startswith("forza_wheelblur"):
        m.program = "gloss"
    elif "_lights" in name or "g_texDecalNormalMap" in info.get("params", ()):
        floats = info.get("floats", {})
        # The host's Lights material keeps specular 1; its gloss copies (dsf_materials
        # GlossMaterial) take 0.0625 at most.
        m.program = "lights" if floats.get("g_hSpecularIntensity", 1.0) >= 0.5 else "gloss"
        m.emissive = True
    else:
        m.program = "chassis"
        m.cull_backfaces = m.kind == "textured" and info.get("cull_backfaces", False)
    m.name, m.uid = info.get("path", ""), uid
    if m.program != "glass":
        floats = info.get("floats")
        if uid in WHEEL_BLUR_UIDS and not floats:
            floats = {"g_hReflectionAmount": 1.0}
        m.shading = dsf_shading(m.program, floats)
