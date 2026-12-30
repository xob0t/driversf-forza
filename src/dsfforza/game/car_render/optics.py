"""Forza lamp optics, including backing, cover and glass passes."""

from __future__ import annotations

import numpy as np

from dsfforza.game.car_render.lighting import GROUND_AMBIENT, KEY_POWER, SKY_AMBIENT, Lighting, _environment
from dsfforza.game.car_render.model import Material, Optics, _srgb_to_linear
from dsfforza.game.car_render.sampling import _sample, _sample_clamp


def _shade_optics_mul(mat: Material, uv: np.ndarray) -> np.ndarray:
    """FORZA_LensMultiply (DESTCOLOR, ZERO): max(srgb_to_linear(tex.rgb) * scale + bias, 0)."""
    opt = mat.optics or Optics("mul")
    lin = (
        _srgb_to_linear(_sample(mat.texture, uv)[:, :3])
        if mat.texture is not None
        else np.ones((len(uv), 3), np.float32)
    )
    scale = np.asarray(opt.scale, np.float32)
    bias = np.asarray(opt.bias, np.float32)
    return np.maximum(lin * scale + bias, 0.0).astype(np.float32)


def _glow(opt, lvl):
    full = np.asarray(opt.glow_color, np.float32)
    if opt.run_lvl <= 0:
        return full * lvl[:, None]
    run = np.asarray(opt.glow_run_color, np.float32)
    run_t = np.clip(lvl / opt.run_lvl, 0.0, 1.0)[:, None]
    brk_t = np.clip((lvl - opt.run_lvl) / max(1.0 - opt.run_lvl, 1e-4), 0.0, 1.0)[:, None]
    return (run + (full - run) * brk_t) * run_t


def _fh4_unlit(tex, ndv, pbr, diffuse, env):
    """lighting_ch1normlite_ch1mask CarLightScenario lines 1228-1235."""
    metal, gloss = pbr
    grazing = np.minimum(np.exp2(-9.28 * ndv), 0.475 * gloss)
    t = (1.04166663 * gloss * grazing + (0.018229166 * gloss - 0.015625))[:, None]
    f0 = tex if metal else 0.04
    ibl = np.clip(f0 * ((0.25 * gloss + 0.75) - t) + t, 0.0, 1.0)
    return ibl * env if metal else tex * diffuse + ibl * env


def _shade_optics_refl(
    mat: Material,
    n: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    *,
    uv=None,
    lamp=None,
    lamp_rgb=None,
) -> np.ndarray:
    """FORZA_LensReflect (ONE, ONE): Forza detail_glass_* pass 1 Fresnel clearcoat.
    Forza writes E^2 * k into its sqrt(linear) RT without sqrt(), so linear energy (at B=0)
    is (E^2 * k)^2 with LDR-clamped envmap and reflectionScaler = 1.0."""
    opt = mat.optics or Optics("refl")
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0.0, 1.0)
    p = np.where(
        cos_v > 0.0, np.power(np.maximum(cos_v, 0.0), opt.fresnel_power), 1.0 if opt.fresnel_power == 0.0 else 0.0
    )
    f = opt.fresnel_scale * p + opt.fresnel_bias_a
    k = np.maximum(opt.glancing + (opt.direct - opt.glancing) * f, 0.0)
    refl = ray - 2 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    lit = np.clip(occlusion * 1.6, 0.0, 1.0)[:, None]
    env_ldr = np.clip(_environment(refl) * lighting.env, 0.0, 1.0)
    refl_term = env_ldr * k[:, None]
    result = (refl_term * refl_term) * lit
    if opt.inv_slot_scale < 0.0 and uv is not None and mat.texture is not None:
        result = result * _sample(mat.texture, uv)[:, 3:4]
    elif opt.inv_slot_scale > 0 and lamp is not None and lamp_rgb is not None and mat.texture is not None:
        on = lamp >= 0
        if on.any():
            lvl = np.clip(lamp_rgb[lamp[on]].max(axis=1) * opt.inv_slot_scale, 0.0, 1.0)
            result[on] += _sample(mat.texture, uv[on])[:, 3:4] * _glow(opt, lvl)
    return np.maximum(result, 0.0).astype(np.float32)


def _eval_backing_rgb(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Evaluate decoded Forza unlit + live DSF-driven glow for `FORZA_LampBacking` / `FORZA_LampGlass`.
    Returns `(col_hdr (N, 3), tex_a (N,), fr_raw (N,))`."""
    opt = mat.optics or Optics("backing")
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0.0, 1.0)
    fres = opt.f0 + (1.0 - opt.f0) * (1.0 - cos_v) ** 5
    fr_raw = opt.fresnel_scalar * fres
    fr = np.clip(fr_raw, 0.0, 1.0)
    if mat.texture is not None:
        t = _sample(mat.texture, uv)
        tex_lin = _srgb_to_linear(t[:, :3])
        tex_a = t[:, 3]
    else:
        tex_lin = np.ones((len(n), 3), np.float32)
        tex_a = np.ones(len(n), np.float32)
    occ = occlusion[:, None]
    lit = np.clip(occ * 1.6, 0.0, 1.0)
    amb = (GROUND_AMBIENT + (SKY_AMBIENT - GROUND_AMBIENT) * (1.0 + n[:, 1:2]) / 2.0) * occ * lighting.ambient
    hl = np.clip(0.5 * (n @ light) + 0.5, 0.0, 1.0) ** 2
    dir_light = hl[:, None] * KEY_POWER * lighting.key * lit
    refl = ray - 2.0 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    env_lit = np.clip(_environment(refl) * lighting.env, 0.0, 1.0) * (1.0 + (lit - 1.0) * opt.env_dampner)

    gc = np.asarray(opt.glass_color[:3], np.float32)[None, :]
    amb_c = np.asarray(opt.ambient_color, np.float32)[None, :]
    brake_tint = np.ones((len(n), 3), np.float32)
    emission = np.zeros((len(n), 3), np.float32)
    if opt.inv_slot_scale > 0.0 and lamp is not None and lamp_rgb is not None:
        on = lamp >= 0
        if on.any():
            lc = np.maximum(lamp_rgb[lamp[on]], 0.0)
            lvl = np.clip(lc.max(axis=1) * opt.inv_slot_scale, 0.0, 1.0)
            glow_c = np.asarray(opt.glow_color, np.float32)[None, :]
            if opt.mask_mode >= 3:
                thresh = opt.run_lvl + 0.005 if opt.run_lvl > 0.0 else 0.005
                brake_on = lvl > thresh
                if brake_on.any():
                    idx_on = np.flatnonzero(on)[brake_on]
                    brake_tint[idx_on] = glow_c
            else:
                g_col = _glow(opt, lvl)
                if opt.mask_mode >= 2:
                    emission[on] = g_col
                elif opt.mask_mode == 1:
                    emission[on] = tex_lin[on] * g_col
                else:
                    emission[on] = tex_a[on, None] * g_col

    dir_term = gc * opt.paint_scale * dir_light
    if opt.fh4_pbr is not None:
        unlit = _fh4_unlit(tex_lin, cos_v, opt.fh4_pbr, dir_light + amb, env_lit)
    elif opt.is_lamp_glass:
        unlit = tex_lin * (gc * amb_c * amb + dir_term + (env_lit - dir_term) * fr[:, None])
    elif opt.is_fm4:
        unlit = amb_c * amb + tex_lin * (dir_term * brake_tint + opt.cube_scale * env_lit)
    else:
        unlit = tex_lin * (gc * brake_tint * (opt.paint_scale * dir_light + amb_c * amb) + opt.cube_scale * env_lit)
    return np.clip(unlit + emission, 0.0, 1024.0).astype(np.float32), tex_a, fr_raw


def _shade_optics_backing(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> np.ndarray:
    """FORZA_LampBacking (opaque): decoded Forza lamp/reflector/opaque-lights_gls_* in linear HDR."""
    col, _, _ = _eval_backing_rgb(mat, light, n, uv, ray, occlusion, lighting, lamp, lamp_rgb)
    return col


def _shade_optics_glass(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray]:
    """FORZA_LampGlass (ONE, INVSRCALPHA premul): translucent lights_gls_* / reflector."""
    opt = mat.optics or Optics("lamp_glass")
    col, tex_a, fr_raw = _eval_backing_rgb(mat, light, n, uv, ray, occlusion, lighting, lamp, lamp_rgb)
    if opt.is_lamp_glass:
        a = np.full(len(n), opt.max_opacity, np.float32)
    else:
        a = np.minimum(np.maximum(np.maximum(tex_a, opt.glass_color[3]) + fr_raw, 0.0), opt.max_opacity).astype(
            np.float32
        )
    a_lin = np.clip(a * (2.0 - a), 0.0, 1.0).astype(np.float32)
    add = np.clip((a * a)[:, None] * col, 0.0, 1024.0).astype(np.float32)
    through = np.repeat((1.0 - a_lin)[:, None], 3, axis=1)
    return add, through


def _fetch_cover_slot_lvl(slot_f: float, inv_scale: float, lamp_rgb: np.ndarray, lamp_by_byte: dict | None) -> float:
    b = int(round(slot_f))
    if b <= 0 or inv_scale <= 0.0:
        return 0.0
    if lamp_by_byte is not None:
        idx = lamp_by_byte.get(b)
    else:
        idx = b - 1 if 0 < b <= len(lamp_rgb) else None
    if idx is None or not (0 <= idx < len(lamp_rgb)):
        return 0.0
    lc = np.maximum(lamp_rgb[idx], 0.0)
    return float(min(1.0, max(0.0, float(lc.max()) * inv_scale)))


def _cover_emit_add(
    opt: Optics,
    emit_tex: np.ndarray,
    uv: np.ndarray,
    pos_local: np.ndarray | None,
    a: np.ndarray,
    cover_rgb: np.ndarray,
    lamp: np.ndarray | None,
    lamp_rgb: np.ndarray,
    lamp_by_byte: dict | None = None,
) -> np.ndarray:
    """Extra premultiplied linear RGB from FORZA_LampCover g_texCoverEmitMap."""
    src_xy = pos_local[:, :2] if pos_local is not None else uv
    em_uv = np.column_stack(
        (src_xy[:, 0] * opt.emit_uv[0] + opt.emit_uv[2], src_xy[:, 1] * opt.emit_uv[1] + opt.emit_uv[3])
    )
    em = _sample_clamp(emit_tex, em_uv)
    one_minus_a = 1.0 - a
    if opt.cover_v4:
        lvl_l = np.array(
            [
                _fetch_cover_slot_lvl(opt.cover_slot_l[c], opt.cover_inv_scale[c], lamp_rgb, lamp_by_byte)
                for c in range(4)
            ],
            dtype=np.float32,
        )
        lvl_r = np.array(
            [
                _fetch_cover_slot_lvl(opt.cover_slot_r[c], opt.cover_inv_scale[c], lamp_rgb, lamp_by_byte)
                for c in range(4)
            ],
            dtype=np.float32,
        )
        is_left = (pos_local[:, 0] >= 0.0)[:, None] if pos_local is not None else np.ones((len(a), 1), bool)
        lvl = np.where(is_left, lvl_l[None, :], lvl_r[None, :])
        c0 = np.asarray(opt.cover_col0, np.float32)[None, :]
        if opt.cover_run_lvl0 > 0.0:
            c0r = np.asarray(opt.cover_col0_run, np.float32)[None, :]
            run_t = np.clip(lvl[:, 0] / opt.cover_run_lvl0, 0.0, 1.0)[:, None]
            brk_t = np.clip((lvl[:, 0] - opt.cover_run_lvl0) / max(1.0 - opt.cover_run_lvl0, 1e-4), 0.0, 1.0)[:, None]
            col0 = (c0r + (c0 - c0r) * brk_t) * run_t
        else:
            col0 = c0 * lvl[:, 0:1]
        col1 = np.asarray(opt.cover_col1, np.float32)[None, :] * lvl[:, 1:2]
        col2 = np.asarray(opt.cover_col2, np.float32)[None, :] * lvl[:, 2:3]
        col3 = np.asarray(opt.cover_col3, np.float32)[None, :] * lvl[:, 3:4]
        em_sq = em * em
        b_emit = em_sq[:, 3:4] * col0 + em_sq[:, 0:1] * col1 + em_sq[:, 1:2] * col2 + em_sq[:, 2:3] * col3
        return (2.0 * a * one_minus_a)[:, None] * np.sqrt(np.maximum(cover_rgb, 0.0) * np.maximum(b_emit, 0.0))
    # Legacy v3 path
    em_rear = (pos_local[:, 2] <= opt.emit_mid_z).astype(np.float32) if pos_local is not None else 1.0
    m_emit = (em[:, 0] * em[:, 0]) * opt.emit_max * em_rear
    m_dsf = em[:, 3] * em_rear
    lc = np.zeros((len(a), 3), np.float32)
    if lamp is not None:
        lit_l = lamp >= 0
        if lit_l.any():
            lc[lit_l] = np.maximum(lamp_rgb[lamp[lit_l]], 0.0)
    b_forza = m_emit[:, None] * lc
    b_excess = np.maximum(m_emit - m_dsf, 0.0)[:, None] * lc
    return ((one_minus_a * one_minus_a)[:, None] * b_excess) + (
        (2.0 * a * one_minus_a)[:, None] * np.sqrt(np.maximum(cover_rgb, 0.0) * b_forza)
    )


def _shade_optics_cover(
    mat: Material,
    light: np.ndarray,
    n: np.ndarray,
    uv: np.ndarray,
    ray: np.ndarray,
    occlusion: np.ndarray,
    lighting: Lighting,
    lamp: np.ndarray | None = None,
    lamp_rgb: np.ndarray | None = None,
    pos_local: np.ndarray | None = None,
    lamp_by_byte: dict | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """FORZA_LampCover (ONE, INVSRCALPHA premul): decoded Forza glass / lights_glass shader.
    Outputs premultiplied a^2 * cover_rgb + Forza sqrt-RT cross-term and transmittance (1 - a)^2."""
    opt = mat.optics or Optics("cover")
    cos_v = np.clip(-np.einsum("ni,ni->n", n, ray), 0.0, 1.0)
    fres = opt.f0 + (1.0 - opt.f0) * (1.0 - cos_v) ** 5
    fr_raw = opt.fresnel_scalar * fres
    fr = np.clip(fr_raw, 0.0, 1.0)
    if opt.is_textured and mat.texture is not None:
        t = _sample(mat.texture, uv)
        tex_lin = _srgb_to_linear(t[:, :3])
        albedo = tex_lin * opt.paint_scale
        tex_a = t[:, 3]
    else:
        tex_lin = np.ones((len(n), 3), np.float32)
        albedo = tex_lin
        tex_a = np.zeros(len(n), np.float32)
    gc_rgb = np.asarray(opt.glass_color[:3], np.float32)
    gc_w = opt.glass_color[3]
    spec_rgb = np.asarray(opt.spec_color, np.float32)
    occ = occlusion[:, None]
    lit = np.clip(occ * 1.6, 0.0, 1.0)
    hl = np.clip(0.5 * (n @ light) + 0.5, 0.0, 1.0) ** 2
    dir_light = hl[:, None] * KEY_POWER * lighting.key * lit
    refl = ray - 2 * np.einsum("ni,ni->n", ray, n)[:, None] * n
    rdl = np.clip(refl @ light, 0.0, 1.0)
    sp_pow = np.where(rdl > 0.0, np.power(rdl, opt.spec_power), 1.0 if opt.spec_power == 0.0 else 0.0)
    sp = sp_pow * opt.spec_intensity * lighting.key * occ[:, 0]
    env_lit = np.clip(_environment(refl) * lighting.env, 0.0, 1.0) * (1.0 + (lit - 1.0) * opt.env_dampner)
    if opt.is_textured:
        lit_base = albedo * gc_rgb * dir_light
        env_term = env_lit * tex_lin
        a = np.minimum(np.maximum(np.maximum(tex_a, gc_w) + sp + fr_raw, 0.0), opt.max_opacity)
    else:
        lit_base = gc_rgb * (0.4 + 0.6 * hl)[:, None] + (sp[:, None] * spec_rgb)
        env_term = env_lit
        a = np.minimum(np.maximum(gc_w + sp + fr_raw, 0.0), opt.max_opacity)
    cover_rgb = lit_base * (1.0 - fr[:, None]) + env_term * fr[:, None]
    a_lin = np.clip(a * (2.0 - a), 0.0, 1.0).astype(np.float32)
    add = np.maximum((a * a)[:, None] * cover_rgb, 0.0)
    if (
        opt.emit_max > 0.0
        and mat.emit_texture is not None
        and lamp_rgb is not None
        and (opt.cover_v4 or lamp is not None)
    ):
        add = add + _cover_emit_add(
            opt, mat.emit_texture, uv, pos_local, a, cover_rgb, lamp, lamp_rgb, lamp_by_byte=lamp_by_byte
        )
    through = np.repeat((1.0 - a_lin)[:, None], 3, axis=1)
    return np.clip(add, 0.0, 1024.0).astype(np.float32), through.astype(np.float32)
