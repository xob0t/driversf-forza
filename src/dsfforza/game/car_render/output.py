"""Camera fitting, frame shading, compositing, shadows and garage rendering."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.game.car_render.fragments import _fragments
from dsfforza.game.car_render.lighting import DAY, EXPOSURE, GARAGE_STUDIO, Lighting, _light, display
from dsfforza.game.car_render.model import VANILLA_CAMERA, Camera, Material, Scene, _linear_to_srgb
from dsfforza.game.car_render.optics import (
    _shade_optics_cover,
    _shade_optics_glass,
    _shade_optics_mul,
    _shade_optics_refl,
)
from dsfforza.game.car_render.physical import _shade_glass, _shade_lens, _shade_trim
from dsfforza.game.car_render.raster import Frame, rasterize
from dsfforza.game.car_render.sampling import _sample
from dsfforza.game.car_render.studio import _shade, _sky_occlusion
from dsfforza.game.car_render.view import _barycentrics, _surface, _View

# TODO(fit, #550): the old world-space floor remains available through shade() and
# serves as the frozen survey control. It lost to the held-out profile (.35018 vs .03813).
COMPARE_SHADOW_ALPHA = 0.75

# Garage only. Horizontal and vertical offsets, Gaussian radius, peak alpha
# byte and reference height in card pixels. Five grouped folds, 142 cards,
# alpha MAE .04396 vs .35129 before (research/gui-assets.md, "Garage drop shadow").
GARAGE_SHADOW = (-6, 9, 2, 92, 232)


def _shadow(view: _View, k: np.ndarray) -> np.ndarray:
    """Soft contact shadow alpha where the view ray meets the floor under the car."""
    from dsfforza import _accel

    half = (view.hi - view.lo) / 2
    cx, cz = float(view.centre[0]), float(view.centre[2])
    soft = 0.28  # m; TODO(fit, #550): the footprint (0.92, 0.95) and softness are chosen
    fast = _accel.car_render_shadow(
        k,
        view.eye,
        view.fwd,
        view.right,
        view.up,
        view.width,
        view.height,
        view.focal,
        view.ground,
        cx,
        cz,
        float(half[0] * 0.92),
        float(half[2] * 0.95),
        soft,
        COMPARE_SHADOW_ALPHA,
    )
    if fast is not None:
        return fast
    ray = view.rays(k)
    t = (view.ground - view.eye[1]) / np.minimum(ray[:, 1], -1e-6)
    hit = view.eye[None] + ray * t[:, None]
    dx = np.abs(hit[:, 0] - cx) - half[0] * 0.92
    dz = np.abs(hit[:, 2] - cz) - half[2] * 0.95
    outside = np.hypot(np.clip(dx, 0, None), np.clip(dz, 0, None)) + np.minimum(np.maximum(dx, dz), 0)
    a = np.clip(0.5 - outside / soft, 0, 1)
    a = a * a * (3 - 2 * a)
    return np.where(t > 0, a * COMPARE_SHADOW_ALPHA, 0.0)


def coverage(scene: Scene, camera: Camera, width: int, height: int) -> np.ndarray:
    """(height, width) bool: pixels the car covers (for the camera fit)."""
    from dsfforza import _accel

    view = _View(scene, camera, width, height)
    fast = _accel.car_render_coverage(
        scene._pos_f32(), view.eye, view.fwd, view.right, view.up, width, height, view.focal
    )
    if fast is not None:
        return fast
    sx, sy, sz = view.project(scene.pos)
    keep = np.flatnonzero(sz.min(axis=1) > 1e-3)
    k, _, _ = _fragments(sx[keep], sy[keep], 1 / sz[keep], width, height)
    mask = np.zeros(width * height, bool)
    mask[k] = True
    return mask.reshape(height, width)


FIT_GRID = (range(24, 53, 4), range(0, 29, 4), (0.9, 1.1, 1.3, 1.6, 2.0, 2.6, 3.5, 5.0))


def fit_camera(scene: Scene, score, size: tuple[int, int] = (360, 240)) -> tuple[float, Camera]:
    """The camera whose coverage mask scores best: a coarse grid over yaw, pitch
    and distance (FIT_GRID), then 1-degree / 10% steps around the best."""
    best = (-math.inf, VANILLA_CAMERA)
    for yaw in FIT_GRID[0]:
        for pitch in FIT_GRID[1]:
            for dist in FIT_GRID[2]:
                cam = Camera(float(yaw), float(pitch), dist)
                best = max(best, (score(coverage(scene, cam, *size)), cam), key=lambda b: b[0])
    c = best[1]
    for yaw in np.arange(c.yaw - 3, c.yaw + 3.5, 1.0):
        for pitch in np.arange(max(0.0, c.pitch - 3), c.pitch + 3.5, 1.0):
            for f in (0.82, 0.9, 1.0, 1.1, 1.22):
                cam = Camera(float(yaw), float(pitch), round(c.distance * f, 3))
                best = max(best, (score(coverage(scene, cam, *size)), cam), key=lambda b: b[0])
    return best


def _emboss_attributes(
    scene: Scene, view: _View, sx, sy, sw, hit: np.ndarray, tri: np.ndarray, n: np.ndarray
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Interpolated s12 tangents and unflipped geometric normals for FORZA_CockpitEmboss_LOD1 hits."""
    if not any(m.emboss is not None for m in scene.materials):
        return None, None
    on = np.flatnonzero(np.array([m.emboss is not None for m in scene.materials])[scene.mat[tri[hit]]])
    if not len(on):
        return None, None
    ids = tri[hit[on]]
    lam = _barycentrics(view, sx, sy, sw, hit[on], ids)
    tangents = None
    if scene.tangent is not None:
        tangents = np.zeros((len(hit), 4), np.float32)
        tangents[on] = np.einsum("ni,nij->nj", lam, scene.tangent[ids])
    # Preserve unflipped geometric normals for FORZA_CockpitEmboss_LOD1 so
    # cross(N, T) * h and N_bump match HLSL even when dot(N, ray) > 0.
    emboss_n = n.copy()
    raw_n = np.einsum("ni,nij->nj", lam, scene.nrm[ids])
    emboss_n[on] = raw_n / np.maximum(np.linalg.norm(raw_n, axis=1, keepdims=True), 1e-9)
    return tangents, emboss_n


def shade(
    scene: Scene,
    frame: Frame,
    lighting: Lighting = DAY,
    lamp_rgb: np.ndarray | None = None,
    shadow: bool = True,
    *,
    forza_state: object | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Linear colour (size, 3) and straight alpha (size,) of a rasterised frame.
    lamp_rgb (L, 3): each of scene.lamps' emission in this light (dsf_lamp_rgb).
    forza_state: optional ForzaLampState driving exact Forza decoded lamp shaders."""
    view = frame.view
    light = _light(view)
    sx, sy, sw = frame.sx, frame.sy, frame.sw
    size = view.width * view.height
    tri = frame.tri
    colour = np.zeros((size, 3), np.float32)
    alpha = np.zeros(size, np.float32)
    hit = np.flatnonzero(tri >= 0)
    if len(hit):
        n, uv, ao, ray = _surface(scene, view, sx, sy, sw, hit, tri[hit])
        lamp = scene.lamp[tri[hit]] if scene.lamp is not None else None
        fibres = None
        if scene.fibre is not None:
            fibres = np.zeros_like(n)
            on = np.flatnonzero(np.array([m.weave is not None for m in scene.materials])[scene.mat[tri[hit]]])
            ids = tri[hit[on]]
            lam = _barycentrics(view, sx, sy, sw, hit[on], ids)
            fibres[on] = np.einsum("ni,nij->nj", lam, scene.fibre[ids])
        tangents, emboss_n = _emboss_attributes(scene, view, sx, sy, sw, hit, tri, n)
        c, _ = _shade(
            scene,
            view,
            light,
            n,
            uv,
            ao,
            ray,
            scene.mat[tri[hit]],
            lighting,
            lamp,
            lamp_rgb,
            forza_state=forza_state,
            fibres=fibres,
            tangents=tangents,
            emboss_n=emboss_n,
        )
        colour[hit] = c
        alpha[hit] = 1
    # Floor shadow under everything else.
    if shadow:
        empty = np.flatnonzero(alpha == 0)
        if len(empty):
            alpha[empty] = _shadow(view, empty)
    # See-through layers, far first.
    for on, gtri in reversed(frame.layers):
        n, uv, ao, ray = _surface(scene, view, sx, sy, sw, on, gtri)
        mats = scene.mat[gtri]
        present = (
            np.flatnonzero(np.bincount(mats, minlength=len(scene.materials)))
            if len(mats)
            else np.empty(0, dtype=np.intp)
        )
        for m in present:
            sel = np.flatnonzero(mats == m)
            px = on[sel]
            mat = scene.materials[m]
            if mat.forza_lamp is not None:
                from dsfforza.harness import forza_render as fr

                lp = scene.lamp[gtri[sel]] if scene.lamp is not None else None
                colour[px], alpha[px] = fr.composite_forza_layer(
                    colour[px], alpha[px], mat, light, n[sel], uv[sel], ray[sel], lighting, forza_state, lp, lamp_rgb
                )
                continue
            if mat.kind == "optics_mul":
                # DESTCOLOR, ZERO: multiplies existing surface colour, leaves alpha unchanged.
                colour[px] = colour[px] * _shade_optics_mul(mat, uv[sel])
                continue
            if mat.kind == "optics_refl":
                # ONE, ONE: additive Fresnel clearcoat over the multiplied lens.
                add_r = _shade_optics_refl(
                    mat,
                    n[sel],
                    ray[sel],
                    _sky_occlusion(ao[sel], n[sel, 1]),
                    lighting,
                    uv=uv[sel],
                    lamp=scene.lamp[gtri[sel]] if scene.lamp is not None else None,
                    lamp_rgb=lamp_rgb,
                )
                a = alpha[px]
                new_a = np.clip(np.maximum(a, add_r.max(axis=1)), 0.0, 1.0)
                colour[px] = (colour[px] * a[:, None] + add_r) / np.maximum(new_a[:, None], 1e-6)
                alpha[px] = new_a
                continue
            add_c, through_c = _shade_transparent_mat(
                scene,
                view,
                sx,
                sy,
                sw,
                mat,
                light,
                n[sel],
                uv[sel],
                ao[sel],
                ray[sel],
                px,
                gtri[sel],
                lighting,
                lamp_rgb,
            )
            a = alpha[px]
            new_a = 1 - (1 - a) * through_c.mean(axis=1)
            colour[px] = (colour[px] * a[:, None] * through_c + add_c) / np.maximum(new_a[:, None], 1e-6)
            alpha[px] = new_a
    return colour, alpha


def _shade_transparent_mat(
    scene: Scene,
    view: _View,
    sx,
    sy,
    sw,
    mat: Material,
    light,
    n,
    uv,
    ao,
    ray,
    px,
    tri_sel,
    lighting: Lighting,
    lamp_rgb,
) -> tuple[np.ndarray, np.ndarray]:
    if mat.kind == "trim_alpha":
        occ = _sky_occlusion(ao, n[:, 1])
        rgb, _ = _shade_trim(mat, view, light, n, uv, occ, ray, lighting, None)
        a = _sample(mat.texture, uv)[:, 3:4] if mat.texture is not None else np.ones((len(n), 1), np.float32)
        return (rgb * a).astype(np.float32), np.repeat((1.0 - a).astype(np.float32), 3, axis=1)
    if mat.kind == "optics_glass":
        occ = _sky_occlusion(ao, n[:, 1])
        lamp = scene.lamp[tri_sel] if scene.lamp is not None else None
        return _shade_optics_glass(mat, light, n, uv, ray, occ, lighting, lamp, lamp_rgb)
    if mat.kind == "optics_cover":
        occ = _sky_occlusion(ao, n[:, 1])
        lamp = scene.lamp[tri_sel] if scene.lamp is not None else None
        pos_loc = None
        if mat.optics is not None and mat.optics.emit_max > 0.0 and mat.emit_texture is not None:
            lam_c = _barycentrics(view, sx, sy, sw, px, tri_sel)
            pt_c = scene.pos[tri_sel]
            pos_loc = (lam_c[:, 0:1] * pt_c[:, 0] + lam_c[:, 1:2] * pt_c[:, 1]) + lam_c[:, 2:3] * pt_c[:, 2]
        lamp_by_byte = scene.info.get("lamp_by_byte") if isinstance(scene.info, dict) else None
        return _shade_optics_cover(
            mat, light, n, uv, ray, occ, lighting, lamp, lamp_rgb, pos_loc, lamp_by_byte=lamp_by_byte
        )
    if mat.kind == "lens":
        occ = _sky_occlusion(ao, n[:, 1])
        lamp = scene.lamp[tri_sel] if scene.lamp is not None else None
        return _shade_lens(mat, light, n, uv, ray, occ, lighting, lamp, lamp_rgb)
    return _shade_glass(mat, light, n, uv, ray, lighting)


def to_rgba(
    colour: np.ndarray,
    alpha: np.ndarray,
    width: int,
    height: int,
    lighting: Lighting = DAY,
    *,
    active: np.ndarray | None = None,
) -> np.ndarray:
    """(height, width, 4) uint8 straight-alpha RGBA of shade()'s linear colour."""
    if lighting.exposure is None:
        from dsfforza import _accel

        use_tg = lighting.tint != (1.0, 1.0, 1.0) or lighting.gamma != 1.0
        fast = _accel.car_render_to_rgba(
            colour,
            alpha,
            width,
            height,
            lighting.tint,
            lighting.gamma,
            EXPOSURE,
            use_tint_gamma=use_tg,
            active=active,
        )
        if fast is not None:
            return fast
    out = np.zeros((width * height, 4), np.uint8)
    if lighting.exposure is None:
        if active is not None:
            if len(active):
                ac = colour[active]
                nz_sub = (ac[:, 0] != 0) | (ac[:, 1] != 0) | (ac[:, 2] != 0)
                if nz_sub.any():
                    nz = active[nz_sub]
                    rgb = _linear_to_srgb(display(ac[nz_sub], lighting))
                    out[nz, :3] = np.clip(rgb * 255 + 0.5, 0, 255).astype(np.uint8)
                aa = alpha[active]
                an_sub = aa > 0
                if an_sub.any():
                    out[active[an_sub], 3] = np.clip(aa[an_sub] * 255 + 0.5, 0, 255).astype(np.uint8)
        else:
            nz = np.flatnonzero((colour[:, 0] != 0) | (colour[:, 1] != 0) | (colour[:, 2] != 0))
            if len(nz):
                rgb = _linear_to_srgb(display(colour[nz], lighting))
                out[nz, :3] = np.clip(rgb * 255 + 0.5, 0, 255).astype(np.uint8)
            an = np.flatnonzero(alpha > 0)
            if len(an):
                out[an, 3] = np.clip(alpha[an] * 255 + 0.5, 0, 255).astype(np.uint8)
    else:
        rgb = _linear_to_srgb(display(colour, lighting))
        out[:, :3] = np.clip(rgb * 255 + 0.5, 0, 255).astype(np.uint8)
        out[:, 3] = np.clip(alpha * 255 + 0.5, 0, 255).astype(np.uint8)
    return out.reshape(height, width, 4)


def _garage_shadow(rgba: np.ndarray, params: tuple[float, float, float, float, float]) -> None:
    """Place the studio drop shadow behind the straight-alpha car in place."""
    from PIL import Image, ImageFilter

    dx, dy, sigma, peak, height = map(float, params)
    alpha = rgba[..., 3]
    rows = np.flatnonzero((alpha > 250).any(axis=1))
    if not len(rows):
        return
    # The card compositor scales the solid box (alpha > 250), excluding the
    # shadow. Work in those same units before the crop and area filter.
    scale = int(rows[-1] + 1 - rows[0]) / height
    h_img, w_img = alpha.shape
    radius = sigma * scale
    ox, oy = round(dx * scale), round(dy * scale)
    # Crop GaussianBlur to the non-zero alpha bbox padded by >5*sigma so boundary pixels are exact.
    any_y = np.flatnonzero(alpha.any(axis=1))
    any_x = np.flatnonzero(alpha.any(axis=0))
    pad = max(16, math.ceil(radius * 5.0) + 4)
    sy0, sy1 = max(0, int(any_y[0]) - pad), min(h_img, int(any_y[-1]) + 1 + pad)
    sx0, sx1 = max(0, int(any_x[0]) - pad), min(w_img, int(any_x[-1]) + 1 + pad)
    blurred = np.asarray(Image.fromarray(alpha[sy0:sy1, sx0:sx1]).filter(ImageFilter.GaussianBlur(radius)))
    # Overlap between blurred pasted at (sx0 + ox, sy0 + oy) and [0..h_img, 0..w_img].
    dy0, dx0 = max(0, sy0 + oy), max(0, sx0 + ox)
    dy1, dx1 = min(h_img, sy1 + oy), min(w_img, sx1 + ox)
    if dy0 >= dy1 or dx0 >= dx1:
        return
    cov = blurred[dy0 - (sy0 + oy) : dy1 - (sy0 + oy), dx0 - (sx0 + ox) : dx1 - (sx0 + ox)]
    sub_alpha = alpha[dy0:dy1, dx0:dx1]
    ry, rx = np.nonzero((cov > 0) & (sub_alpha < 255))
    if not len(ry):
        return
    a = sub_alpha[ry, rx].astype(float)
    # Black behind the car changes alpha but preserves premultiplied RGB.
    combined = a + (1 - a / 255) * cov[ry, rx] * (peak / 255)
    sub_rgba = rgba[dy0:dy1, dx0:dx1]
    sub_rgba[ry, rx, :3] = np.rint(sub_rgba[ry, rx, :3] * (a / combined)[:, None])
    sub_alpha[ry, rx] = np.rint(combined)


def render(scene: Scene, camera: Camera = VANILLA_CAMERA, width: int = 900, height: int = 480) -> np.ndarray:
    """(height, width, 4) uint8 straight-alpha RGBA: the car, its glass and its
    floor shadow on a transparent background."""
    frame = rasterize(scene, _View(scene, camera, width, height))
    colour, alpha = shade(scene, frame, GARAGE_STUDIO, shadow=False)
    hit = np.flatnonzero(frame.tri >= 0)
    if frame.layers:
        active_mask = np.zeros(width * height, bool)
        active_mask[hit] = True
        for on, _ in frame.layers:
            active_mask[on] = True
        active = np.flatnonzero(active_mask)
    else:
        active = hit
    rgba = to_rgba(colour, alpha, width, height, GARAGE_STUDIO, active=active)
    _garage_shadow(rgba, GARAGE_SHADOW)
    return rgba
