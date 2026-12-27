"""Opaque and alpha-tested visibility, then transparent depth peeling."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from dsfforza.game.car_render.fragments import _fragments, _iter_fragments
from dsfforza.game.car_render.model import (
    _OPTICS_RANK,
    OPAQUE_OPTICS_KINDS,
    OPTICS_KINDS,
    TRANSPARENT_KINDS,
    Scene,
    _srgb_to_linear,
)
from dsfforza.game.car_render.sampling import _U8_SRGB_LIN, _sample, _sample_raw
from dsfforza.game.car_render.view import _barycentrics, _View

# TODO(fit, #550): kept only for render_compare (interior=True) and dsff_accel opaque
# parity tests. Driver.exe 1.04 never draws kind 1 and kind 2 together: all vehicle draw
# paths (0x8a8b50, 0x8a8c2e, 0x8a4f42, 0x8a5103, 0x8e6259, 0x8f15b6) map one scalar mask
# (2 -> kind 2, 0x40 -> kind 1, else kind 0), and gui_assets.render_car passes
# interior=False. Default solid cull state is D3DCULL_CW (0x00BBC491, rs_cullmode = 2;
# 100% of vanilla solid shared and kind-2 local MACOs). See research/gui-assets.md.
BACK_FACE_BIAS = 4e-4  # relative depth: about 2 mm at the camera's distance
INTERIOR_BIAS = (2e-3, 3e-2)  # behind glass, elsewhere: about 1.3 cm and 20 cm
INTERIOR_LENS_BIAS = 0.5  # behind lamp glass (kind "lens"): the interior loses to any exterior surface


_MAX_TRI = np.iinfo(np.int64).max


def _commit_z_f32(depth: np.ndarray, tri: np.ndarray, fk: np.ndarray, fw: np.ndarray, ft: np.ndarray) -> None:
    """Stream float32 fragments into (depth, tri), breaking ties by smallest triangle index."""
    old = depth[fk]
    np.maximum.at(depth, fk, fw)
    win = fw == depth[fk]
    if not win.any():
        return
    wk, wf, wt, wold = fk[win], fw[win], ft[win], old[win]
    improved = wf > wold
    if improved.any():
        tri[wk[improved]] = _MAX_TRI
    np.minimum.at(tri, wk, wt)


def _raster_opaque(
    scene: Scene,
    view: _View,
    sx: np.ndarray,
    sy: np.ndarray,
    sw: np.ndarray,
    tri_ids: np.ndarray,
    back: np.ndarray,
    depth: np.ndarray,
    tri: np.ndarray,
    *,
    has_alpha_test: bool,
    bias_ctx=None,
) -> None:
    """Stream opaque triangles `tri_ids` into `(depth, tri)` largest-tiles-first with early z-reject."""
    if not len(tri_ids):
        return
    from dsfforza import _accel

    if not has_alpha_test:
        if _accel.car_render_opaque(
            sx,
            sy,
            sw,
            tri_ids,
            back,
            view.width,
            view.height,
            BACK_FACE_BIAS,
            depth,
            tri,
            bias_ctx=bias_ctx,
            int_bias=INTERIOR_BIAS,
            lens_bias=INTERIOR_LENS_BIAS,
        ):
            return
    else:
        alpha_textures = [m.texture if (m.alpha_test and m.texture is not None) else None for m in scene.materials]
        if _accel.car_render_opaque_alpha(
            sx,
            sy,
            sw,
            tri_ids,
            back,
            view.width,
            view.height,
            BACK_FACE_BIAS,
            depth,
            tri,
            scene.uv,
            scene.mat,
            alpha_textures,
            bias_ctx=bias_ctx,
            int_bias=INTERIOR_BIAS,
            lens_bias=INTERIOR_LENS_BIAS,
        ):
            return
        tested = np.array([t is not None for t in alpha_textures])
        is_at = tested[scene.mat[tri_ids]]
        non_at = tri_ids[~is_at]
        if len(non_at) and _accel.car_render_opaque(
            sx,
            sy,
            sw,
            non_at,
            back,
            view.width,
            view.height,
            BACK_FACE_BIAS,
            depth,
            tri,
            bias_ctx=bias_ctx,
            int_bias=INTERIOR_BIAS,
            lens_bias=INTERIOR_LENS_BIAS,
        ):
            tri_ids = tri_ids[is_at]
            if not len(tri_ids):
                return
    for fk, fw, local_t in _iter_fragments(
        sx[tri_ids], sy[tri_ids], sw[tri_ids], view.width, view.height, largest_first=True
    ):
        ft = tri_ids[local_t]
        fw = np.where(back[ft], fw * (1 - BACK_FACE_BIAS), fw)
        if bias_ctx is not None:
            glass_w, lens_w, behind_lamp = bias_ctx
            bias = np.where(glass_w[fk] > fw, INTERIOR_BIAS[0], INTERIOR_BIAS[1])
            bias = np.where((lens_w[fk] > fw) | ((glass_w[fk] > fw) & behind_lamp[fk]), INTERIOR_LENS_BIAS, bias)
            # Preserve the double-precision product, then compare and tie-break
            # at buffer precision so a fragment equals its own stored depth (#320).
            fw = (fw * (1 - bias)).astype(depth.dtype)
        keep = fw >= depth[fk]
        if not keep.any():
            continue
        fk, fw, ft = fk[keep], fw[keep], ft[keep]
        if has_alpha_test:
            fk, fw, ft = _alpha_cut(scene, view, sx, sy, sw, fk, fw, ft)
            if not len(fk):
                continue
        _commit_z_f32(depth, tri, fk, fw, ft)


def _nearest(k, w, t, size: int):
    """Per pixel the fragment with the largest float32 1 / z (the earliest triangle
    among equals): (depth (size,), triangle (size,), -1 where none)."""
    depth = np.full(size, -np.inf, np.float32)
    w = np.asarray(w, dtype=depth.dtype)
    np.maximum.at(depth, k, w)
    win = w == depth[k]
    tri = np.full(size, np.iinfo(np.int64).max, np.int64)
    np.minimum.at(tri, k[win], t[win])
    tri[tri == np.iinfo(np.int64).max] = -1
    return depth, tri


@dataclass
class Frame:
    """One view rasterised: per pixel the nearest opaque triangle (tri, -1 for none) and
    its 1 / z (depth), and up to `layers` see-through layers in front of it (pixels,
    triangles), nearest first. tri and the layers are the ID buffer."""

    view: _View
    sx: np.ndarray
    sy: np.ndarray
    sw: np.ndarray
    depth: np.ndarray
    tri: np.ndarray
    layers: list


def _alpha_cut(scene: Scene, view: _View, sx, sy, sw, k, w, t):
    """Drop the fragments of alpha-tested materials on texels with alpha under 0.5."""
    tested = np.array([m.alpha_test and m.texture is not None for m in scene.materials])
    if not tested.any():
        return k, w, t
    sel = np.flatnonzero(tested[scene.mat[t]])
    if not len(sel):
        return k, w, t
    lam = _barycentrics(view, sx, sy, sw, k[sel], t[sel])
    uv = np.einsum("nc,nci->ni", lam, scene.uv[t[sel]])
    drop = np.zeros(len(sel), bool)
    mats = scene.mat[t[sel]]
    for m in np.unique(mats):
        on = mats == m
        drop[on] = _sample(scene.materials[m].texture, uv[on])[:, 3] < 0.5
    keep = np.ones(len(k), bool)
    keep[sel[drop]] = False
    return k[keep], w[keep], t[keep]


# DSF GLOBAL_Glass / _LOD1 / _LOD5 pixel shader (GPCH 47/55/60/61/62/63,
# Vehicles_Functions.hlsl:93): add_pp r1, r0.z, -0.01; texkill r1 on sRGB-decoded
# g_texDiffuseMap (00122b77dffa1227, DDS dwCaps 0x409008 & 0x8000). Discards intact
# state-0 interior crack/shard overlay fragments (blue == 0) and shattered holes.
GLASS_TEXKILL_THRESHOLD = 0.01


def _glass_texkill(scene: Scene, view: _View, sx, sy, sw, k, w, t):
    """Drop GLOBAL_Glass* fragments whose linearised blue texel fails DSF's texkill."""
    if not len(k):
        return k, w, t
    tested = np.array([m.glass_texkill and m.texture is not None for m in scene.materials])
    if not tested.any():
        return k, w, t
    sel = np.flatnonzero(tested[scene.mat[t]])
    if not len(sel):
        return k, w, t
    lam = _barycentrics(view, sx, sy, sw, k[sel], t[sel])
    uv = np.einsum("nc,nci->ni", lam, scene.uv[t[sel]])
    drop = np.zeros(len(sel), bool)
    mats = scene.mat[t[sel]]
    for m in np.unique(mats):
        on = mats == m
        raw = _sample_raw(scene.materials[m].texture, uv[on])[:, 2]
        blue = _U8_SRGB_LIN[raw] if raw.dtype == np.uint8 else _srgb_to_linear(raw)
        drop[on] = blue < GLASS_TEXKILL_THRESHOLD
    if not drop.any():
        return k, w, t
    keep = np.ones(len(k), bool)
    keep[sel[drop]] = False
    return k[keep], w[keep], t[keep]


def rasterize(scene: Scene, view: _View, layers: int = 2) -> Frame:
    """The frame's ID buffer: nearest opaque triangle per pixel and the see-through
    layers in front of it."""
    from dsfforza import _accel

    width, height = view.width, view.height
    proj = _accel.car_render_project(
        scene.pos, scene.nrm, view.eye, view.fwd, view.right, view.up, width, height, view.focal
    )
    if proj is not None:
        sx, sy, sw, ok, back = proj
    else:
        sx, sy, sz = view.project(scene.pos)
        ok = sz.min(axis=1) > 1e-3
        sw = np.where(ok[:, None], 1 / np.maximum(sz, 1e-3), 0)
        # The two-sided fallback uses vertex normals for its depth bias. Materials
        # with known culling use projected winding below, independent of normals.
        centre = ((scene.pos[:, 0] + scene.pos[:, 1]) + scene.pos[:, 2]) / np.float32(3.0)
        nmean = ((scene.nrm[:, 0] + scene.nrm[:, 1]) + scene.nrm[:, 2]) / np.float32(3.0)
        cd = centre - view.eye
        back = ((nmean[:, 0] * cd[:, 0] + nmean[:, 1] * cd[:, 1]) + nmean[:, 2] * cd[:, 2]) > 0
    size = width * height
    glass = scene.transparent
    is_optics_mat = np.array([m.kind in OPTICS_KINDS for m in scene.materials])
    is_trim_alpha = np.array([m.kind == "trim_alpha" for m in scene.materials])
    has_optics = bool(is_optics_mat.any() or is_trim_alpha.any())
    is_forza_trans = np.array([m.forza_lamp is not None and m.kind in TRANSPARENT_KINDS for m in scene.materials])
    has_forza_trans = bool(is_forza_trans.any())
    opaque_cull = np.array([m.cull_backfaces for m in scene.materials])
    has_opaque_cull = bool(opaque_cull.any())
    opaque_keep = ok & ~glass
    glass_keep = ok & glass
    # Native FORZA_* lamp optics shaders, alpha-blended grilles (Forza bucket 0x29), and Forza
    # race lens/cover layers render with D3DCULL_CW (rs_cullmode = 2): CCW front-facing meshes
    # have negative signed area in Y-down screen space.
    if has_optics or has_forza_trans or has_opaque_cull:
        proj_area = (sx[:, 1] - sx[:, 0]) * (sy[:, 2] - sy[:, 0]) - (sy[:, 1] - sy[:, 0]) * (sx[:, 2] - sx[:, 0])
        cull_mat = is_optics_mat | is_trim_alpha | is_forza_trans
        glass_keep &= ~(cull_mat[scene.mat] & (proj_area >= 0))
        if has_opaque_cull:
            single = opaque_cull[scene.mat] & ~glass
            opaque_keep &= ~(single & (proj_area >= 0))
            back = back & ~single  # no BACK_FACE_BIAS on surviving front faces
    opaque_t = np.flatnonzero(opaque_keep)
    glass_t = np.flatnonzero(glass_keep)
    gk, gw, gt = _fragments(
        sx[glass_t], sy[glass_t], sw[glass_t], width, height, top_left=has_optics or has_forza_trans
    )
    gk, gw, gt = _glass_texkill(scene, view, sx, sy, sw, gk, gw, glass_t[gt])
    has_alpha_test = any(m.alpha_test and m.texture is not None for m in scene.materials)
    depth = np.full(size, -np.inf, np.float32)
    tri = np.full(size, _MAX_TRI, np.int64)
    has_inside = scene.inside is not None and bool(scene.inside.any()) and not bool(scene.inside.all())
    if has_inside:
        ext_t = opaque_t[~scene.inside[opaque_t]]
        int_t = opaque_t[scene.inside[opaque_t]]
        _raster_opaque(scene, view, sx, sy, sw, ext_t, back, depth, tri, has_alpha_test=has_alpha_test)
        kinds = np.array([m.kind for m in scene.materials])[scene.mat[gt]]
        glass_w = np.full(size, -np.inf, np.float32)
        np.maximum.at(glass_w, gk[kinds == "glass"], gw[kinds == "glass"])
        lens_w = np.full(size, -np.inf, np.float32)
        is_lens = (kinds == "lens") | np.isin(kinds, OPTICS_KINDS)
        np.maximum.at(lens_w, gk[is_lens], gw[is_lens])
        ext = np.where(tri < _MAX_TRI, tri, -1)
        lamp_mat = np.array(
            [m.emissive or m.forza_lamp is not None or m.kind in OPAQUE_OPTICS_KINDS for m in scene.materials] + [False]
        )
        behind_lamp = lamp_mat[np.where(ext >= 0, scene.mat[np.maximum(ext, 0)], -1)]
        _raster_opaque(
            scene,
            view,
            sx,
            sy,
            sw,
            int_t,
            back,
            depth,
            tri,
            has_alpha_test=has_alpha_test,
            bias_ctx=(glass_w, lens_w, behind_lamp),
        )
    else:
        _raster_opaque(scene, view, sx, sy, sw, opaque_t, back, depth, tri, has_alpha_test=has_alpha_test)
    tri[tri == _MAX_TRI] = -1
    peel_layers = max(layers, 4) if has_forza_trans else layers
    out = _peel_transparent(scene, gk, gw, gt, depth, size, peel_layers, has_optics=has_optics)
    return Frame(view, sx, sy, sw, depth, tri, out)


def _peel_simple(gk: np.ndarray, gw: np.ndarray, gt: np.ndarray, size: int, layers: int) -> list:
    out = []
    for _ in range(layers):
        if not len(gk):
            break
        gdepth, gtri = _nearest(gk, gw, gt, size)
        on = np.flatnonzero(gtri >= 0)
        if not len(on):
            break
        out.append((on, gtri[on]))
        behind = gw < gdepth[gk] * (1 - 1e-4)
        gk, gw, gt = gk[behind], gw[behind], gt[behind]
    return out


def _peel_modl_ordered(
    gord: np.ndarray, gk: np.ndarray, gw: np.ndarray, gt: np.ndarray, size: int, layers: int
) -> list:
    """Emit archive MODL extra=0x7 submodels in ascending order 0..T-1 (reversed for shade()).
    Within each submodel, keep every overlapping front-facing fragment in ascending triangle
    draw order (matching GPU z-write disabled rendering)."""
    ordered = gord >= 0
    draw_seq: list[tuple[np.ndarray, np.ndarray]] = []
    for o in np.unique(gord[ordered]).tolist():
        sel = gord == o
        sk, st = gk[sel], gt[sel]
        if not len(sk):
            continue
        order = np.lexsort((st, sk))
        sk_s, st_s = sk[order], st[order]
        starts = np.flatnonzero(np.concatenate(([True], sk_s[1:] != sk_s[:-1])))
        runs = np.diff(np.append(starts, np.intp(len(sk_s))))
        occ = np.arange(len(sk_s)) - np.repeat(starts, runs)
        for rank in range(int(occ.max()) + 1):
            m = occ == rank
            draw_seq.append((sk_s[m], st_s[m]))
    if (~ordered).any():
        draw_seq.extend(reversed(_peel_simple(gk[~ordered], gw[~ordered], gt[~ordered], size, layers)))
    draw_seq.reverse()
    return draw_seq


def _peel_transparent(
    scene: Scene,
    gk: np.ndarray,
    gw: np.ndarray,
    gt: np.ndarray,
    depth: np.ndarray,
    size: int,
    layers: int,
    *,
    has_optics: bool,
) -> list:
    """Resolve see-through layers in front of opaque depth.

    When ``scene.trans_order`` records archive MODL ``extra = 0x7`` submodel indices
    (Driver.exe 0x006C2663 ``i & 0xF`` sort key), transparent submodels are emitted in
    exact archive submodel order ``0..T-1`` (reversed into ``frame.layers`` because
    ``shade()`` composites ``reversed(frame.layers)``), matching GPU draw order without
    depth-reordering or a 5-layer cap. Synthetic/Forza scenes without ``trans_order``
    fall back to depth peeling (with rank tie-breaking for coplanar optics twins)."""
    if not len(gk):
        return []
    front = gw > depth[gk]
    gk, gw, gt = gk[front], gw[front], gt[front]
    if not len(gk):
        return []
    if scene.trans_order is not None and has_optics:
        gord = scene.trans_order[gt]
        if (gord >= 0).any():
            return _peel_modl_ordered(gord, gk, gw, gt, size, layers)
    if not has_optics:
        return _peel_simple(gk, gw, gt, size, layers)
    mat_rank = np.array([_OPTICS_RANK.get(m.kind, 4) for m in scene.materials], np.int32)
    out = []
    for _ in range(max(layers, 5)):
        if not len(gk):
            break
        grank = mat_rank[scene.mat[gt]]
        gw_key = gw * (1.0 + grank.astype(np.float32) * 1e-6)
        _, gtri = _nearest(gk, gw_key, gt, size)
        on = np.flatnonzero(gtri >= 0)
        if not len(on):
            break
        out.append((on, gtri[on]))
        win_rank = np.full(size, -1, np.int32)
        win_rank[on] = mat_rank[scene.mat[gtri[on]]]
        win_w = np.full(size, -np.inf, np.float32)
        is_win = gtri[gk] == gt
        np.maximum.at(win_w, gk[is_win], gw[is_win])
        ww = win_w[gk]
        behind = (gw < ww * (1 - 1e-4)) | ((gw <= ww * (1 + 1e-4)) & (grank < win_rank[gk]))
        gk, gw, gt = gk[behind], gw[behind], gt[behind]
    return out
