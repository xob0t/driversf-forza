"""Studio material shading and dispatch to physical and lamp shaders."""

from __future__ import annotations

import numpy as np

from dsfforza.game.car_render.lighting import (
    DAY,
    DIRECTIONAL_OCCLUSION,
    GROUND_AMBIENT,
    KEY_POWER,
    SKY_AMBIENT,
    Lighting,
    _environment,
)
from dsfforza.game.car_render.model import PAINT_KINDS, SHADING, Material, Scene
from dsfforza.game.car_render.optics import _shade_optics_backing
from dsfforza.game.car_render.physical import _decal_base, _shade_emboss, _shade_physical, _shade_trim
from dsfforza.game.car_render.sampling import _U8_F32, _U8_SRGB_LIN, _base, _base_u8, _sample, _sample_raw
from dsfforza.game.car_render.view import _View


def _sky_occlusion(ao: np.ndarray, ny: np.ndarray) -> np.ndarray:
    """Undo the open-hemisphere sky factor (1 + n_y) / 2 from baked s0.w (#597)."""
    # TODO(fit, #550): physical=True / render_compare only (garage pictures use GPCH 26's
    # direct ao and 1 + 0.66 * (ao - 1) via GARAGE_STUDIO.ao_direct).
    hem = (1.0 + np.asarray(ny, dtype=np.float64)) * 0.5
    ao64 = np.asarray(ao, dtype=np.float64)
    occ = np.full(np.broadcast(ao64, hem).shape, 0.15, dtype=np.float64)
    np.divide(ao64, hem, out=occ, where=hem > 0.0)
    return np.clip(occ, 0.15, 1.0).astype(np.float32, copy=False)


def _studio_base(mat: Material, uv_sel: np.ndarray, cos_v: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray | None]:
    """(base_linear (n, 3), chrome_mask (n,) or None) for `_shade_studio`."""
    if mat.kind in PAINT_KINDS:
        colour = mat.paint.at(cos_v) if mat.paint is not None else np.broadcast_to(mat.colour, (n, 3))
    else:
        colour = mat.colour
    if mat.texture is None:
        return _base(mat, None, colour, n), None
    raw = _sample_raw(mat.texture, uv_sel)
    if mat.decal:
        sample = _U8_F32[raw] if raw.dtype == np.uint8 else raw
        return _decal_base(mat, sample, mat.paint.at(cos_v), cos_v), None
    chrome_mask = None
    if mat.kind == "chrome" and mat.packed:
        chrome_mask = _U8_F32[raw[:, 1]] if raw.dtype == np.uint8 else raw[:, 1]
    base = _base_u8(mat, raw, colour, n) if raw.dtype == np.uint8 else _base(mat, raw, colour, n)
    return base, chrome_mask


def _shade_studio(
    mat: Material,
    light: np.ndarray,
    nn: np.ndarray,
    uv_sel: np.ndarray,
    occ_1d: np.ndarray,
    rr: np.ndarray,
    lighting: Lighting,
    ao_1d: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    sh = SHADING[("metallic" if mat.paint.metallic else "paint") if mat.decal else mat.kind]
    if not mat.decal and (mat.texture is None or mat.texture.dtype == np.uint8):
        from dsfforza import _accel

        if mat.kind in PAINT_KINDS:
            mat_mode = 1
        elif mat.kind == "chrome":
            mat_mode = 4 if (mat.packed and mat.texture is not None) else 3
        elif mat.packed and mat.texture is not None:
            mat_mode = 2
        else:
            mat_mode = 0
        fast = _accel.car_render_shade_studio(
            nn,
            uv_sel,
            occ_1d,
            rr,
            ao_1d,
            light,
            sh,
            lighting,
            mat_mode,
            mat.colour,
            mat.paint if mat.kind in PAINT_KINDS else None,
            mat.texture,
            _U8_SRGB_LIN,
            _U8_F32,
        )
        if fast is not None:
            return fast
    dot_rn = (rr[:, 0] * nn[:, 0] + rr[:, 1] * nn[:, 1]) + rr[:, 2] * nn[:, 2]
    cos_v = np.clip(-dot_rn, 0, 1)
    base, chrome_mask = _studio_base(mat, uv_sel, cos_v, len(nn))
    f = sh.f0 + (1 - sh.f0) * (1 - cos_v) ** 5
    refl = rr - (2 * dot_rn)[:, None] * nn
    blur = refl if sh.gloss == 1.0 else refl * sh.gloss + nn * (1 - sh.gloss)
    blur = blur / np.maximum(np.sqrt((blur[:, 0:1] ** 2 + blur[:, 1:2] ** 2) + blur[:, 2:3] ** 2), 1e-9)
    env = _environment(blur) * lighting.env if lighting.env != 1.0 else _environment(blur)
    if lighting.ao_direct and ao_1d is not None:
        occ = np.clip(ao_1d, 0.0, 1.0)[:, None]
        occ_dir = np.clip(1.0 + DIRECTIONAL_OCCLUSION * (occ - 1.0), 0.0, 1.0)
        spec_occ_term = occ_dir
    else:
        occ = occ_1d[:, None]
        occ_dir = np.clip(occ * 1.6, 0, 1)
        spec_occ_term = occ
    gnd = GROUND_AMBIENT * lighting.ground * lighting.ambient
    sky = SKY_AMBIENT * lighting.ambient
    ambient = (gnd + (sky - gnd) * (1 + nn[:, 1:2]) / 2) * occ
    lambert = np.clip(nn @ light, 0, None)[:, None] * (KEY_POWER * lighting.key)
    half = light[None] - rr
    half /= np.sqrt((half[:, 0:1] ** 2 + half[:, 1:2] ** 2) + half[:, 2:3] ** 2)
    ndh = (nn[:, 0] * half[:, 0] + nn[:, 1] * half[:, 1]) + nn[:, 2] * half[:, 2]
    spec_scale = lighting.key if lighting.spec is None else lighting.spec
    spec = sh.highlight * np.clip(ndh, 0, None) ** sh.power * spec_scale
    diffuse = base * (ambient + lambert * occ_dir)
    if chrome_mask is not None:
        # GPCH 20/66: diffuse uses tex.r, specular and reflection mask by tex.g.
        return diffuse + env * chrome_mask[:, None] * occ_dir + (spec * chrome_mask)[:, None] * spec_occ_term, f
    if sh.diffuse != 1.0:
        diffuse *= sh.diffuse
    r = (f * sh.reflect)[:, None]
    spec_occ = spec[:, None] * spec_occ_term
    if mat.kind == "chrome":
        return diffuse + env * base * r * occ + spec_occ, f
    return diffuse * (1 - r) + env * r * occ_dir + spec_occ, f


def _shade_material_slice(
    mat: Material,
    view: _View,
    light,
    nn,
    uv_m,
    occ_m,
    ray_m,
    ao_m,
    lighting: Lighting,
    lamp_m,
    lamp_rgb,
    forza_state,
    fib_m,
    tan_m=None,
    emb_n_m=None,
) -> tuple[np.ndarray, np.ndarray | None]:
    if mat.emboss is not None:
        return _shade_emboss(
            mat, view, light, emb_n_m if emb_n_m is not None else nn, uv_m, ao_m, ray_m, lighting, tan_m
        )
    if mat.trim is not None:
        return _shade_trim(
            mat,
            view,
            light,
            nn,
            uv_m,
            occ_m,
            ray_m,
            lighting,
            fib_m if (fib_m is not None and mat.weave is not None) else None,
        )
    if mat.forza_lamp is not None:
        from dsfforza.harness import forza_render as fr

        return fr.shade_forza_opaque(mat, light, nn, uv_m, ray_m, lighting, forza_state, lamp_m, lamp_rgb), None
    if mat.kind == "optics_backing":
        return _shade_optics_backing(mat, light, nn, uv_m, ray_m, occ_m, lighting, lamp_m, lamp_rgb), None
    if mat.shading is not None:
        rgb, f = _shade_physical(mat, view, light, nn, uv_m, occ_m, ray_m, lighting)
        if mat.emissive and lamp_rgb is not None and lamp_m is not None and mat.texture is not None:
            on = lamp_m >= 0
            if on.any():
                rgb[on] += _sample(mat.texture, uv_m[on])[:, 3:4] * lamp_rgb[lamp_m[on]]
        return rgb, f
    return _shade_studio(mat, light, nn, uv_m, occ_m, ray_m, lighting, ao_m)


def _shade(
    scene: Scene,
    view: _View,
    light,
    n,
    uv,
    ao,
    ray,
    mats,
    lighting: Lighting = DAY,
    lamp=None,
    lamp_rgb=None,
    *,
    forza_state=None,
    fibres=None,
    tangents=None,
    emboss_n=None,
) -> tuple[np.ndarray, np.ndarray]:
    """Linear colour of opaque surface points, and their Fresnel term. lamp (N,): each
    point's lamp index (-1 none) into lamp_rgb (L, 3) for the emissive materials."""
    out = np.zeros((len(n), 3), np.float32)
    fres = np.zeros(len(n), np.float32)
    if not len(mats):
        return out, fres
    counts = np.bincount(mats, minlength=len(scene.materials))
    present = np.flatnonzero(counts)
    need_occ = (not lighting.ao_direct) or any(
        scene.materials[m].trim is not None
        or scene.materials[m].kind == "optics_backing"
        or scene.materials[m].shading is not None
        for m in present
    )
    occlusion = _sky_occlusion(ao, n[:, 1]) if need_occ else np.empty(len(n), np.float32)
    if len(present) > 2:
        order = np.argsort(mats, kind="mergesort")
        n_s, uv_s, ao_s, ray_s = n[order], uv[order], ao[order], ray[order]
        occ_s = occlusion[order] if need_occ else occlusion
        lamp_s = lamp[order] if lamp is not None else None
        fib_s = fibres[order] if fibres is not None else None
        tan_s = tangents[order] if tangents is not None else None
        emb_n_s = emboss_n[order] if emboss_n is not None else None
        out_s = np.zeros((len(n), 3), np.float32)
        fres_s = np.zeros(len(n), np.float32)
        pos = 0
        for m in present:
            end = pos + int(counts[m])
            rgb, f = _shade_material_slice(
                scene.materials[m],
                view,
                light,
                n_s[pos:end],
                uv_s[pos:end],
                occ_s[pos:end],
                ray_s[pos:end],
                ao_s[pos:end],
                lighting,
                lamp_s[pos:end] if lamp_s is not None else None,
                lamp_rgb,
                forza_state,
                fib_s[pos:end] if fib_s is not None else None,
                tan_s[pos:end] if tan_s is not None else None,
                emb_n_s[pos:end] if emb_n_s is not None else None,
            )
            out_s[pos:end] = rgb
            if f is not None:
                fres_s[pos:end] = f
            pos = end
        out[order] = out_s
        fres[order] = fres_s
        return out, fres
    for m in present:
        sel = np.flatnonzero(mats == m)
        rgb, f = _shade_material_slice(
            scene.materials[m],
            view,
            light,
            n[sel],
            uv[sel],
            occlusion[sel],
            ray[sel],
            ao[sel],
            lighting,
            lamp[sel] if lamp is not None else None,
            lamp_rgb,
            forza_state,
            fibres[sel] if fibres is not None else None,
            tangents[sel] if tangents is not None else None,
            emboss_n[sel] if emboss_n is not None else None,
        )
        out[sel] = rgb
        if f is not None:
            fres[sel] = f
    return out, fres
