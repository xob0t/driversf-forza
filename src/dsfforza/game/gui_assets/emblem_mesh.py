"""Find, cluster and rasterize model-script emblems on Forza car meshes."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from .sources import read_xds_rgba

# --- Forza model-script emblem nameplates (issue #139, research/gui-assets.md) ----------
#
# Vanilla DSF vehicles_font nameplates are each car's own logotype (141 plates: width
# median 97 px, p90 99, max 100; height 8..47, median 21, p90 37; luminance p50 median 186,
# p90 median 238, top/mid/bottom median 198/192/171). Most Forza cars carry their own
# exterior model-script badge in `<media>.carbin` (`emblem`, `badge`, `badge_chrome`, plus
# adjacent trunk/bumper `chrome` lettering like BMW M6) textured from `nodamage.xds`
# (Forza's main-carbin atlas; `nodamage_LOD0.xds` is for `_lod0`/`_cockpit` carbins and can
# have different UV packing). Criteria below were measured across all 721 cached Forza cars
# (zero per-car exceptions): 286/672 non-vanilla cars extract an authentic Forza script; the
# remaining 386 (and offline/Web Builder builds without cached carbin/nodamage) fall back
# cleanly to `nameplate()` while vanilla-matched cars keep their stock DSF plate.

EMBLEM_MATERIALS = frozenset({"emblem", "badge", "badge_chrome"})
EMBLEM_CHROME_SECTIONS = frozenset({"trunk", "bumperra"})
EMBLEM_EXCLUDE_SECTIONS = (
    "headlight",
    "taillight",
    "interior",
    "wheel",
    "caliper",
    "rotor",
    "seat",
    "steering",
    "dash",
    "engine",
    "exhaust",
    "undercarriage",
    "mirror",
    "cage",
    "glass",
    "lexan",
)
EMBLEM_ALPHA_CUT = 128  # Forza alpha-test threshold (forza_materials.py)
EMBLEM_CLUSTER_GAP_M = 0.022  # 2.2 cm 3D bbox proximity: merges multi-letter scripts, separates keyholes/bezels


def _pca_surface_normal(tri_p: np.ndarray, vn_unit: np.ndarray, areas: np.ndarray) -> np.ndarray | None:
    """Outward plane normal of a shallow/3D-extruded badge via smallest-variance PCA axis."""
    mean_vn = (vn_unit * areas[:, None]).sum(axis=0)
    vn_len = float(np.linalg.norm(mean_vn))
    if vn_len < 1e-6:
        return None
    mean_vn = mean_vn / vn_len
    pts = tri_p.reshape(-1, 3)
    w = np.repeat(areas, 3)
    w_sum = float(w.sum())
    if w_sum <= 1e-12:
        return mean_vn
    center = (pts * w[:, None]).sum(axis=0) / w_sum
    rel = pts - center[None, :]
    eigvals, eigvecs = np.linalg.eigh((rel * w[:, None]).T @ rel / w_sum)
    if eigvals[1] > 1e-8 and eigvals[0] / eigvals[1] < 0.25:
        n = eigvecs[:, 0]
        if float(np.dot(n, mean_vn)) < 0:
            n = -n
        if float(np.dot(n, mean_vn)) > 0.3:
            return n / float(np.linalg.norm(n))
    return mean_vn


def _style_emblem_plate(
    cropped: np.ndarray, normal_dot: np.ndarray | None = None, *, is_flat_chrome: bool = False
) -> np.ndarray:
    """Lift dark/unlit Forza `emblem` cubemap-dependent pixels into vanilla vehicles_font
    luminance range (measured on 141 stock plates: LumP50=186, LumP90=238, top->bot 198->171)
    while keeping authentic colours and bright shading intact."""
    out = cropped.copy()
    mask = out[..., 3] >= EMBLEM_ALPHA_CUT
    if not mask.any():
        return out
    rgb = out[..., :3].astype(np.float32)
    lum = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    val_ch = rgb.max(axis=-1)
    chroma = val_ch - rgb.min(axis=-1)
    lum_p50, lum_p90 = float(np.percentile(lum[mask], 50)), float(np.percentile(lum[mask], 90))
    val_p90 = float(np.percentile(val_ch[mask], 90))
    lum_std, chroma_p90 = float(np.std(lum[mask])), float(np.percentile(chroma[mask], 90))
    chrome_ramp = 230.0 - 56.0 * np.linspace(0.0, 1.0, out.shape[0], dtype=np.float32)[:, None]

    if is_flat_chrome or (chroma_p90 < 28.0 and (lum_p90 < 145.0 or lum_p50 < 90.0)):
        if lum_std > 12.0 and lum_p90 > 35.0:
            p10 = float(np.percentile(lum[mask], 10))
            norm = np.clip((lum - p10) / max(lum_p90 - p10, 15.0), 0.0, 1.0)
            target = 0.65 * chrome_ramp + 0.35 * (120.0 + 125.0 * norm)
        else:
            bevel = (0.72 + 0.28 * np.clip(normal_dot, 0.0, 1.0)) if normal_dot is not None else 1.0
            target = chrome_ramp * bevel
        val = np.clip(np.round(target), 0, 255).astype(np.uint8)
        for c in range(3):
            out[..., c] = np.where(mask, val, 0)
    elif val_p90 < 190.0:
        # Scale by max-channel value (not Rec.601 luma) so saturated reds/blues lift cleanly without clipping to pink.
        gain = min(2.4, 220.0 / max(val_p90, 45.0))
        lifted = np.clip(np.round(rgb * gain), 0, 255).astype(np.uint8)
        out[..., :3] = np.where(mask[..., None], lifted, 0)

    out[..., 3] = np.where(mask, 255, 0).astype(np.uint8)
    out[~mask, :3] = 0
    return out


def _emblem_visible_mask(tri_uv: np.ndarray, tri_meta: list[tuple[str, str]], alpha_ch: np.ndarray) -> np.ndarray:
    """Keep triangles that have at least one texel passing Forza's alpha >= 128 test (or badge_chrome)."""
    th, tw = alpha_ch.shape
    u_s = np.concatenate([tri_uv[:, :, 0], tri_uv[:, :, 0].mean(axis=1, keepdims=True)], axis=1)
    v_s = np.concatenate([tri_uv[:, :, 1], tri_uv[:, :, 1].mean(axis=1, keepdims=True)], axis=1)
    iu = np.clip(np.floor((u_s % 1.0) * tw).astype(np.int32), 0, tw - 1)
    iv = np.clip(np.floor((v_s % 1.0) * th).astype(np.int32), 0, th - 1)
    keep = np.zeros(len(tri_uv), dtype=bool)
    for ti in range(len(tri_uv)):
        if tri_meta[ti][1] == "badge_chrome" or (alpha_ch[iv[ti], iu[ti]] >= EMBLEM_ALPHA_CUT).any():
            keep[ti] = True
            continue
        us, vs = (tri_uv[ti, :, 0] % 1.0) * tw, (tri_uv[ti, :, 1] % 1.0) * th
        x0, x1 = max(0, int(math.floor(us.min()))), min(tw, int(math.ceil(us.max())) + 1)
        y0, y1 = max(0, int(math.floor(vs.min()))), min(th, int(math.ceil(vs.max())) + 1)
        if 0 < x1 - x0 < 512 and 0 < y1 - y0 < 512 and (alpha_ch[y0:y1, x0:x1] >= EMBLEM_ALPHA_CUT).any():
            keep[ti] = True
    return keep


def _collect_adjacent_chrome(
    tri_p: np.ndarray,
    tri_meta: list[tuple[str, str]],
    chrome_by_sec: dict[str, tuple[np.ndarray, np.ndarray]],
) -> tuple[list[np.ndarray], list[np.ndarray], list[np.ndarray], list[tuple[str, str]]]:
    """Pull in small badge-sized rear trunk/bumper chrome lettering adjacent (< 2.2 cm) to an
    emblem subsection (e.g. BMW M6's chrome 'M6' touching the colored '///' emblem)."""
    extra_p, extra_n, extra_uv, extra_meta = [], [], [], []
    for sec_name, (ch_p, ch_n) in chrome_by_sec.items():
        sec_idx = [i for i, (sn, _) in enumerate(tri_meta) if sn == sec_name]
        if not sec_idx:
            continue
        small = ((ch_p.max(axis=1) - ch_p.min(axis=1)) < 0.06).all(axis=1)
        if not small.any():
            continue
        ch_p_s, ch_n_s = ch_p[small], ch_n[small]
        emb_min, emb_max = tri_p[sec_idx].min(axis=1), tri_p[sec_idx].max(axis=1)
        for grp in _cluster_triangles_3d(ch_p_s):
            idx = np.array(grp, dtype=np.int32)
            gp = ch_p_s[idx]
            gmin, gmax = gp.min(axis=(0, 1)), gp.max(axis=(0, 1))
            bspan = sorted((gmax - gmin).tolist())
            if bspan[2] > 0.16 or bspan[1] > 0.06:
                continue
            touch = ((emb_min <= gmax + EMBLEM_CLUSTER_GAP_M) & (emb_max >= gmin - EMBLEM_CLUSTER_GAP_M)).all(axis=1)
            if not touch.any():
                continue
            # Require the chrome letters to share the touching emblem's vertical baseline (drops trunk molding strips).
            e_y0, e_y1 = float(emb_min[touch, 1].min()), float(emb_max[touch, 1].max())
            if gmin[1] >= e_y0 - 0.015 and gmax[1] <= e_y1 + 0.015:
                extra_p.append(gp)
                extra_n.append(ch_n_s[idx])
                extra_uv.append(np.zeros((len(idx), 3, 2), dtype=np.float64))
                extra_meta.extend([(sec_name, "badge_chrome")] * len(idx))
    return extra_p, extra_n, extra_uv, extra_meta


def _emblem_grid_hash(bmin: np.ndarray, bmax: np.ndarray, gap: float) -> dict[tuple[int, int, int], list[int]]:
    grid: dict[tuple[int, int, int], list[int]] = {}
    for i in range(len(bmin)):
        c0, c1 = np.floor(bmin[i] / gap).astype(int), np.floor(bmax[i] / gap).astype(int)
        if np.any(c1 - c0 > 24):
            continue
        for gx in range(int(c0[0]), int(c1[0]) + 1):
            for gy in range(int(c0[1]), int(c1[1]) + 1):
                for gz in range(int(c0[2]), int(c1[2]) + 1):
                    grid.setdefault((gx, gy, gz), []).append(i)
    return grid


def _cells_touch_3d(lst: list[int], nb: list[int], bmin_l: list, bmax_l: list, gap: float) -> bool:
    for a in lst:
        alo0, alo1, alo2 = bmin_l[a]
        ahi0, ahi1, ahi2 = bmax_l[a]
        ahi0 += gap
        ahi1 += gap
        ahi2 += gap
        for b in nb:
            blo0, blo1, blo2 = bmin_l[b]
            bhi0, bhi1, bhi2 = bmax_l[b]
            if (
                alo0 <= bhi0 + gap
                and alo1 <= bhi1 + gap
                and alo2 <= bhi2 + gap
                and blo0 <= ahi0
                and blo1 <= ahi1
                and blo2 <= ahi2
            ):
                return True
    return False


def _cluster_triangles_3d(tri_p: np.ndarray, gap: float = EMBLEM_CLUSTER_GAP_M) -> list[list[int]]:
    """Group triangles whose 3D bounding boxes are within `gap` metres via spatial grid union-find."""
    from dsfforza import _accel

    n_t = len(tri_p)
    if n_t == 0:
        return []
    fast = _accel.emblem_cluster_3d(tri_p, gap)
    if fast is not None:
        groups: dict[int, list[int]] = {}
        for i, r in enumerate(fast.tolist()):
            groups.setdefault(r, []).append(i)
        return list(groups.values())

    bmin, bmax = tri_p.min(axis=1), tri_p.max(axis=1)
    bmin_l, bmax_l = bmin.tolist(), bmax.tolist()
    parent = list(range(n_t))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    grid = _emblem_grid_hash(bmin, bmax, gap)
    offsets = [(dx, dy, dz) for dx in (0, 1) for dy in (-1, 0, 1) for dz in (-1, 0, 1) if (dx, dy, dz) > (0, 0, 0)]
    for lst in grid.values():
        first = lst[0]
        for other in lst[1:]:
            union(first, other)
    for (cx, cy, cz), lst in grid.items():
        a0 = lst[0]
        for dx, dy, dz in offsets:
            nb = grid.get((cx + dx, cy + dy, cz + dz))
            if nb is not None and find(a0) != find(nb[0]) and _cells_touch_3d(lst, nb, bmin_l, bmax_l, gap):
                union(a0, nb[0])
    groups = {}
    for i in range(n_t):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _rasterize_emblem_cluster(
    px_x: np.ndarray,
    px_y: np.ndarray,
    z2: np.ndarray,
    f_uv: np.ndarray,
    f_cn: np.ndarray,
    f_meta: list[tuple[str, str]],
    normal: np.ndarray,
    tex_rgba: np.ndarray,
    img_w: int,
    img_h: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Orthographically rasterize front-facing badge triangles with z-buffer and alpha-weighted RGB."""
    from dsfforza import _accel

    is_chrome = np.fromiter((m[1] == "badge_chrome" for m in f_meta), dtype=np.uint8, count=len(f_meta))
    fast = _accel.emblem_rasterize(
        px_x, px_y, z2, f_uv, f_cn, is_chrome, normal, tex_rgba, img_w, img_h, EMBLEM_ALPHA_CUT
    )
    if fast is not None:
        return fast

    th, tw = tex_rgba.shape[:2]
    out = np.zeros((img_h, img_w, 4), np.uint8)
    ndot = np.ones((img_h, img_w), np.float32)
    zbuf = np.full((img_h, img_w), -1e9, np.float32)
    for ti in range(len(px_x)):
        xs, ys, zs = px_x[ti], px_y[ti], z2[ti]
        bx0, bx1 = max(0, int(math.floor(xs.min()))), min(img_w, int(math.ceil(xs.max())) + 1)
        by0, by1 = max(0, int(math.floor(ys.min()))), min(img_h, int(math.ceil(ys.max())) + 1)
        area2d = (xs[1] - xs[0]) * (ys[2] - ys[0]) - (ys[1] - ys[0]) * (xs[2] - xs[0])
        if bx0 >= bx1 or by0 >= by1 or abs(area2d) < 1e-9:
            continue
        gy, gx = np.mgrid[by0:by1, bx0:bx1] + 0.5
        w0 = ((xs[1] - gx) * (ys[2] - gy) - (ys[1] - gy) * (xs[2] - gx)) / area2d
        w1 = ((xs[2] - gx) * (ys[0] - gy) - (ys[2] - gy) * (xs[0] - gx)) / area2d
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not inside.any():
            continue
        z = w0[inside] * zs[0] + w1[inside] * zs[1] + w2[inside] * zs[2]
        tri_ndot = float(np.clip(np.dot(f_cn[ti], normal), 0.0, 1.0))
        if f_meta[ti][1] == "badge_chrome":
            shade = int(round(170 + 55 * tri_ndot))
            sample = np.full((len(z), 4), (shade, shade, shade, 255), np.uint8)
        else:
            u = w0[inside] * f_uv[ti, 0, 0] + w1[inside] * f_uv[ti, 1, 0] + w2[inside] * f_uv[ti, 2, 0]
            v = w0[inside] * f_uv[ti, 0, 1] + w1[inside] * f_uv[ti, 1, 1] + w2[inside] * f_uv[ti, 2, 1]
            fx, fy = (u % 1.0) * tw - 0.5, (v % 1.0) * th - 0.5
            ix0, iy0 = np.floor(fx).astype(np.int32), np.floor(fy).astype(np.int32)
            dx, dy = fx - ix0, fy - iy0
            ix0c, ix1c = np.clip(ix0, 0, tw - 1), np.clip(ix0 + 1, 0, tw - 1)
            iy0c, iy1c = np.clip(iy0, 0, th - 1), np.clip(iy0 + 1, 0, th - 1)
            c00, c10 = tex_rgba[iy0c, ix0c].astype(np.float32), tex_rgba[iy0c, ix1c].astype(np.float32)
            c01, c11 = tex_rgba[iy1c, ix0c].astype(np.float32), tex_rgba[iy1c, ix1c].astype(np.float32)
            b00, b10, b01, b11 = (1 - dx) * (1 - dy), dx * (1 - dy), (1 - dx) * dy, dx * dy
            a_out = b00 * c00[:, 3] + b10 * c10[:, 3] + b01 * c01[:, 3] + b11 * c11[:, 3]
            w00, w10, w01, w11 = b00 * c00[:, 3], b10 * c10[:, 3], b01 * c01[:, 3], b11 * c11[:, 3]
            wsum = np.maximum(w00 + w10 + w01 + w11, 1e-6)
            rgb_out = (
                w00[:, None] * c00[:, :3]
                + w10[:, None] * c10[:, :3]
                + w01[:, None] * c01[:, :3]
                + w11[:, None] * c11[:, :3]
            ) / wsum[:, None]
            sample = np.empty((len(z), 4), np.uint8)
            sample[:, :3] = np.clip(np.round(rgb_out), 0, 255).astype(np.uint8)
            sample[:, 3] = np.clip(np.round(a_out), 0, 255).astype(np.uint8)
        ys_i, xs_i = np.nonzero(inside)
        py_i, px_i = by0 + ys_i, bx0 + xs_i
        better = (sample[:, 3] >= EMBLEM_ALPHA_CUT) & (z >= zbuf[py_i, px_i] - 1e-4)
        if better.any():
            zbuf[py_i[better], px_i[better]] = z[better]
            out[py_i[better], px_i[better]] = sample[better]
            ndot[py_i[better], px_i[better]] = tri_ndot
    return out, ndot


def _build_cluster_candidate(
    cp: np.ndarray,
    cn: np.ndarray,
    cfn: np.ndarray,
    cuv: np.ndarray,
    ca: np.ndarray,
    cmeta: list[tuple[str, str]],
    tex_rgba: np.ndarray,
) -> dict | None:
    if float(ca.sum()) < 1e-6:
        return None
    normal = _pca_surface_normal(cp, cn, ca)
    if normal is None:
        return None
    front = ((cfn * normal[None, :]).sum(axis=1) > 0.05) | ((cn * normal[None, :]).sum(axis=1) > 0.15)
    if not front.any():
        return None
    world_up = np.array([0.0, 0.0, -1.0]) if abs(float(normal[1])) > 0.92 else np.array([0.0, 1.0, 0.0])
    right = np.cross(world_up, normal)
    right /= np.linalg.norm(right)
    up = np.cross(normal, right)
    up /= np.linalg.norm(up)

    centroid = (cp[front].mean(axis=1) * ca[front, None]).sum(axis=0) / float(ca[front].sum())
    x, y, z = float(centroid[0]), float(centroid[1]), float(centroid[2])
    nx, ny, nz = float(normal[0]), float(normal[1]), float(normal[2])
    if nz > 0.35 and z > 0.5:
        zone = "rear_center" if abs(x) < 0.10 else ("rear_left" if x < 0 else "rear_right")
    elif abs(nx) > 0.65:
        zone = "side_fender" if z < 0.0 else "side_rear"
    else:
        return None

    rel = cp[front] - centroid[None, None, :]
    x2, y2, z2 = (
        (rel * right[None, None, :]).sum(axis=2),
        -(rel * up[None, None, :]).sum(axis=2),
        (rel * normal[None, None, :]).sum(axis=2),
    )
    x0, x1, y0, y1 = float(x2.min()), float(x2.max()), float(y2.min()), float(y2.max())
    w_m, h_m = x1 - x0, y1 - y0
    if not (0.015 <= w_m <= 0.65 and 0.005 <= h_m <= 0.25):
        return None

    f_uv, f_cn = cuv[front], cn[front]
    f_meta = [m for m, k in zip(cmeta, front) if k]
    scale = min(294.0 / w_m, 108.0 / h_m)
    img_w, img_h = max(8, int(math.ceil(w_m * scale)) + 2), max(8, int(math.ceil(h_m * scale)) + 2)
    out, ndot = _rasterize_emblem_cluster(
        (x2 - x0) * scale + 1.0, (y2 - y0) * scale + 1.0, z2, f_uv, f_cn, f_meta, normal, tex_rgba, img_w, img_h
    )
    on = out[..., 3] >= EMBLEM_ALPHA_CUT
    if not on.any():
        return None
    ys_on, xs_on = np.nonzero(on)
    cy0, cy1, cx0, cx1 = int(ys_on.min()), int(ys_on.max()) + 1, int(xs_on.min()), int(xs_on.max()) + 1
    cropped, c_ndot = out[cy0:cy1, cx0:cx1], ndot[cy0:cy1, cx0:cx1]
    ow_m, oh_m = (cx1 - cx0) / scale, (cy1 - cy0) / scale
    aspect = ow_m / max(oh_m, 1e-6)
    if not (0.052 <= ow_m <= 0.55 and 0.008 <= oh_m <= 0.14 and 1.4 <= aspect <= 10.5):
        return None

    mask = cropped[..., 3] >= EMBLEM_ALPHA_CUT
    fill, col_cov = float(mask.mean()), float(mask.any(axis=0).mean())
    if fill < 0.12 or col_cov < 0.55:
        return None
    rgb_on = cropped[mask, :3].astype(np.float32)
    lum_std = float(np.std(0.299 * rgb_on[:, 0] + 0.587 * rgb_on[:, 1] + 0.114 * rgb_on[:, 2]))
    if fill > 0.94 and lum_std < 12.0:
        return None

    th, tw = tex_rgba.shape[:2]
    non_ch = [i for i, (_, m) in enumerate(f_meta) if m != "badge_chrome"]
    uv_max = 0.0
    if non_ch:
        uv_flat = f_uv[non_ch].reshape(-1, 2)
        uv_w = float((uv_flat[:, 0].max() - uv_flat[:, 0].min()) * tw) * (ow_m / max(w_m, 1e-6))
        uv_h = float((uv_flat[:, 1].max() - uv_flat[:, 1].min()) * th) * (oh_m / max(h_m, 1e-6))
        uv_max = max(uv_w, uv_h)
    is_3d_modeled = len(f_meta) >= 20 and (uv_max < 16.0 or not non_ch)
    if not is_3d_modeled and uv_max < 24.0 and len(f_meta) < 20:
        return None

    styled = _style_emblem_plate(cropped, c_ndot, is_flat_chrome=is_3d_modeled and lum_std < 10.0)
    return {
        "img": styled,
        "raw": cropped,
        "zone": zone,
        "w_cm": ow_m * 100.0,
        "h_cm": oh_m * 100.0,
        "aspect": aspect,
        "pos": (x, y, z),
        "nrm": (nx, ny, nz),
    }


def _collect_carbin_badge_tris(sections: list) -> tuple[list, list, list, list, dict]:
    from dsfforza.formats import carbin

    tri_p_list, tri_n_list, tri_uv_list, tri_meta = [], [], [], []
    chrome_by_sec: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for sec in sections:
        sn = sec.name.lower()
        if sn.startswith(EMBLEM_EXCLUDE_SECTIONS):
            continue
        cand_subs = [s for s in sec.subsections if s.material.lower() in EMBLEM_MATERIALS]
        if not cand_subs:
            continue
        best_lod = min(s.lod for s in cand_subs)
        for sub in cand_subs:
            if sub.lod != best_lod:
                continue
            tris = carbin.sub_tri_array(sub)
            if len(tris) == 0:
                continue
            pos, nrm, uv0, _, _ = carbin.pool_arrays(sec.vertices_for(sub))
            xo, xs, yo, ys = sub.uv_transform[:4]
            uv = uv0 * (xs, ys) + (xo, yo)
            tri_p_list.append(pos[tris])
            tri_n_list.append(nrm[tris])
            tri_uv_list.append(uv[tris])
            tri_meta.extend([(sec.name, sub.material.lower())] * len(tris))
        if sn in EMBLEM_CHROME_SECTIONS:
            cp_l, cn_l = [], []
            for sub in sec.subsections:
                if sub.lod == best_lod and sub.material.lower() == "chrome":
                    tris = carbin.sub_tri_array(sub)
                    if len(tris):
                        pos, nrm, _, _, _ = carbin.pool_arrays(sec.vertices_for(sub))
                        cp_l.append(pos[tris])
                        cn_l.append(nrm[tris])
            if cp_l:
                chrome_by_sec[sec.name] = (np.concatenate(cp_l, axis=0), np.concatenate(cn_l, axis=0))
    return tri_p_list, tri_n_list, tri_uv_list, tri_meta, chrome_by_sec


def _extract_emblem_clusters(car_dir: Path, media: str, gamedbs: list[Path] | None = None) -> list[dict]:
    from dsfforza.convert import forza_materials as fm
    from dsfforza.convert.forza2dsf import materials as f2d_mat
    from dsfforza.formats import carbin

    if not car_dir.is_dir():
        return []
    cb = next((p for p in car_dir.iterdir() if p.is_file() and p.name.lower() == f"{media.lower()}.carbin"), None)
    if cb is None:
        return []
    try:
        tex_path = fm.texture_path(car_dir, fm.NODAMAGE)
        w, h, px = read_xds_rgba(tex_path.read_bytes())
        all_sections = carbin.parse(cb.read_bytes())
    except (OSError, ValueError, carbin.CarbinError):
        return []
    tex_rgba = np.frombuffer(bytes(px), np.uint8).reshape(h, w, 4)
    sections = f2d_mat.vanilla_sections(all_sections, name=media, gamedb=gamedbs or None)
    tri_p_list, tri_n_list, tri_uv_list, tri_meta, chrome_by_sec = _collect_carbin_badge_tris(sections)
    if not tri_p_list:
        return []
    tri_p, tri_n, tri_uv = np.concatenate(tri_p_list), np.concatenate(tri_n_list), np.concatenate(tri_uv_list)
    keep_vis = _emblem_visible_mask(tri_uv, tri_meta, tex_rgba[..., 3])
    tri_p, tri_n, tri_uv = tri_p[keep_vis], tri_n[keep_vis], tri_uv[keep_vis]
    tri_meta = [m for m, k in zip(tri_meta, keep_vis) if k]
    if not len(tri_p):
        return []
    extra_p, extra_n, extra_uv, extra_meta = _collect_adjacent_chrome(tri_p, tri_meta, chrome_by_sec)
    if extra_p:
        tri_p = np.concatenate([tri_p, *extra_p])
        tri_n = np.concatenate([tri_n, *extra_n])
        tri_uv = np.concatenate([tri_uv, *extra_uv])
        tri_meta.extend(extra_meta)

    fn = np.cross(tri_p[:, 1] - tri_p[:, 0], tri_p[:, 2] - tri_p[:, 0])
    areas = 0.5 * np.linalg.norm(fn, axis=1)
    keep = areas > 1e-9
    tri_p, tri_n, tri_uv, areas, fn = tri_p[keep], tri_n[keep], tri_uv[keep], areas[keep], fn[keep]
    tri_meta = [m for m, k in zip(tri_meta, keep) if k]
    if not len(tri_p):
        return []
    fn_unit = fn / np.maximum(np.linalg.norm(fn, axis=1, keepdims=True), 1e-9)
    vn_mean = tri_n.mean(axis=1)
    vn_len = np.linalg.norm(vn_mean, axis=1, keepdims=True)
    vn_unit = np.where(vn_len > 1e-6, vn_mean / np.maximum(vn_len, 1e-6), fn_unit)

    out = []
    for idxs in _cluster_triangles_3d(tri_p):
        idx = np.array(idxs, dtype=np.int32)
        cand = _build_cluster_candidate(
            tri_p[idx], vn_unit[idx], fn_unit[idx], tri_uv[idx], areas[idx], [tri_meta[i] for i in idxs], tex_rgba
        )
        if cand is not None:
            out.append(cand)
    return out
