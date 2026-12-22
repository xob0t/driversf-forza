"""Decal and scratch UVs (UV1): the host's UV1 field and nearest-triangle lookups on it."""

from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path

import numpy as np

from dsfforza.convert.damage.core import (
    FACING_WEIGHT,
    PAINT_MATERIALS,
    Box,
    Grid,
    _angles_of,
    _dot,
    _normal_of,
    _sub,
    load_mesh,
)
from dsfforza.convert.dsf_common import SHARED, SHARED_EXTERIOR
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.formats.vehicle_mesh import child, payload

_SHARED_DECAL_MATS = frozenset(SHARED.values()) | frozenset(SHARED_EXTERIOR.values()) | frozenset(PAINT_MATERIALS)
_DECAL_TEXTURE = bytes.fromhex("00122b6db3fa1227")  # SSIC: shared dent-normal / scratch-mask (alpha) atlas
# Decoded 00122b6db3fa1227 alpha separation across all 150 vanilla hosts: every shatter-bearing lit chart
# has min(alpha) <= 126, while clean/opaque lit charts have >= 163 (and u >= 0.92, v <= 0.15 is alpha == 255).
_SHATTER_ALPHA_LIMIT = 128
_DECAL_CLEAN_CORNER_U = 0.92
_DECAL_CLEAN_CORNER_V = 0.15
# Dedicated bordered broken-lamp shatter tile on SSIC 00122b6db3fa1227 (1024x1024 DXT5;
# measured bright border x=[631..694], y=[201..445], containing the 3 solid broken-lamp
# blobs where both B < 128 and A < 128). Non-lamp vertices (s9.byte2 == 0: paint, trims,
# decals) must never inherit UV1 from this tile (issue #916).
_LAMP_SHATTER_TILE_U = (631.0 / 1024.0, 694.0 / 1024.0)
_LAMP_SHATTER_TILE_V = (201.0 / 1024.0, 445.0 / 1024.0)
_DECAL_BA_CACHE: dict[tuple[str, int, int], tuple[np.ndarray, np.ndarray] | None] = {}


def _decal_ba(stream) -> tuple[np.ndarray, np.ndarray] | None:
    """Decode and cache (blue, alpha) uint8 (H, W) channels of SSIC's shared damage decal atlas."""
    cache_key: tuple[str, int, int] | None = None
    name = getattr(stream, "name", None)
    if isinstance(name, (str, Path)):
        try:
            path = Path(name)
            st = path.stat()
            cache_key = (str(path.resolve()), st.st_size, st.st_mtime_ns)
            if cache_key in _DECAL_BA_CACHE:
                return _DECAL_BA_CACHE[cache_key]
        except OSError:
            cache_key = None

    from dsfforza.formats.chnk import read_chunk, walk
    from dsfforza.formats.dds import decode_dds

    pos0 = stream.tell()
    ba: tuple[np.ndarray, np.ndarray] | None = None
    try:
        root = read_chunk(stream, 0, depth=1)
        ssic = next((e for e in root.entries if e.tag == "SSIC"), None)
        if ssic is not None:
            ssic_chunk = read_chunk(stream, ssic.offset)
            dds = next(
                (
                    payload(stream, child(e, "DXTC"))
                    for _, e in walk(ssic_chunk.entries)
                    if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == _DECAL_TEXTURE
                ),
                None,
            )
            if dds is not None:
                w, h, rgba = decode_dds(dds)
                arr = np.frombuffer(rgba, np.uint8).reshape(h, w, 4)
                ba = (arr[:, :, 2].copy(), arr[:, :, 3].copy())
    except (OSError, ValueError, KeyError, StopIteration):
        ba = None
    finally:
        stream.seek(pos0)
    if cache_key is not None:
        _DECAL_BA_CACHE[cache_key] = ba
    return ba


def _decal_alpha(stream) -> np.ndarray | None:
    """Decode and cache the alpha channel (H, W) uint8 of SSIC's shared damage decal atlas."""
    ba = _decal_ba(stream)
    return ba[1] if ba is not None else None


def _tri_in_lamp_shatter_tile(uvs, decal_blue: np.ndarray, decal_alpha: np.ndarray) -> bool:
    """Whether a triangle samples a broken-lamp shatter blob (B < 128 and A < 128) inside
    00122b6db3fa1227's dedicated bordered lamp shatter tile."""
    h, w = decal_alpha.shape
    (u0, v0), (u1, v1), (u2, v2) = uvs
    u_lo, u_hi = _LAMP_SHATTER_TILE_U
    v_lo, v_hi = _LAMP_SHATTER_TILE_V
    for u, v in (
        (u0, v0),
        (u1, v1),
        (u2, v2),
        ((u0 + u1) * 0.5, (v0 + v1) * 0.5),
        ((u1 + u2) * 0.5, (v1 + v2) * 0.5),
        ((u2 + u0) * 0.5, (v2 + v0) * 0.5),
        ((u0 + u1 + u2) / 3.0, (v0 + v1 + v2) / 3.0),
    ):
        um, vm_v = u % 1.0, v % 1.0
        if u_lo <= um <= u_hi and v_lo <= vm_v <= v_hi:
            ui = min(w - 1, max(0, int(um * w)))
            vi = min(h - 1, max(0, int(vm_v * h)))
            if int(decal_blue[vi, ui]) < _SHATTER_ALPHA_LIMIT and int(decal_alpha[vi, ui]) < _SHATTER_ALPHA_LIMIT:
                return True
    return False


def _chart_has_shatter(tris: list, ns: list[int], decal_alpha: np.ndarray | None) -> bool:
    """Whether a host lit-lamp UV1 chart samples a shatter-bearing cavity (alpha < 128) on 00122b6db3fa1227."""
    if decal_alpha is None:
        return any(not (u >= _DECAL_CLEAN_CORNER_U and v <= _DECAL_CLEAN_CORNER_V) for n in ns for u, v in tris[n][1])
    h, w = decal_alpha.shape
    for n in ns:
        (u0, v0), (u1, v1), (u2, v2) = tris[n][1]
        samples = (
            (u0, v0),
            (u1, v1),
            (u2, v2),
            ((u0 + u1) * 0.5, (v0 + v1) * 0.5),
            ((u1 + u2) * 0.5, (v1 + v2) * 0.5),
            ((u2 + u0) * 0.5, (v2 + v0) * 0.5),
            ((u0 + u1 + u2) / 3.0, (v0 + v1 + v2) / 3.0),
        )
        for u, v in samples:
            ui = min(w - 1, max(0, int((u % 1.0) * w)))
            vi = min(h - 1, max(0, int((v % 1.0) * h)))
            if int(decal_alpha[vi, ui]) < _SHATTER_ALPHA_LIMIT:
                return True
    return False


def _shatter_charts(
    tris: list, chart: list[int], decal_blue: np.ndarray | None, decal_alpha: np.ndarray | None
) -> set[int]:
    """Chart IDs sampling 00122b6db3fa1227's bordered broken-lamp shatter tile."""
    if decal_blue is None or decal_alpha is None:
        return set()
    found: set[int] = set()
    for n, t in enumerate(tris):
        cid = chart[n]
        if cid not in found and _tri_in_lamp_shatter_tile(t[1], decal_blue, decal_alpha):
            found.add(cid)
    return found


def _shatter_lamp_tris(
    tris: list, chart: list[int], lamp_candidates: list[int], decal_alpha: np.ndarray | None
) -> list[int]:
    """Filter lit-lamp candidates to charts that contain broken-lamp shatter alpha on 00122b6db3fa1227."""
    if not lamp_candidates:
        return []
    by_chart: dict[int, list[int]] = defaultdict(list)
    for n in lamp_candidates:
        by_chart[chart[n]].append(n)
    kept = [n for ns in by_chart.values() if _chart_has_shatter(tris, ns, decal_alpha) for n in ns]
    return kept or lamp_candidates


# --- decal / scratch UVs ------------------------------------------------------------
#
# The vehicle pixel shader samples the shared damage-decal texture (SSIC
# 00122b6db3fa1227, 1024x1024 DXT5: dent normals in RGB, scratch mask in
# alpha) and the dirt texture (001251560b05e528) at UV1, semantic 8
# components 2-3 of the 32-byte buffers (paint and lamps). Vanilla cars unwrap
# each panel onto its own tile of that atlas (front bumper top left, rear
# bumper top right, bonnet, boot, sides in the rows below; lamps on the
# small broken-lamp tile). Forza's own UV1 (paint) or the lamp atlas UV would show
# scratch tiles in the wrong places as bright white shapes. Uv1Field projects each new
# vertex onto the nearest host triangle of the same panel and material and
# interpolates the host's UV1 there.


def closest_on_triangle(p, a, b, c):
    """Closest point to p on triangle abc: (squared distance, barycentric (u, v, w))."""
    ab, ac, ap = _sub(b, a), _sub(c, a), _sub(p, a)
    d1, d2 = _dot(ab, ap), _dot(ac, ap)
    if d1 <= 0 and d2 <= 0:
        bary = (1.0, 0.0, 0.0)
    else:
        bp = _sub(p, b)
        d3, d4 = _dot(ab, bp), _dot(ac, bp)
        cp = _sub(p, c)
        d5, d6 = _dot(ab, cp), _dot(ac, cp)
        vc, vb, va = d1 * d4 - d3 * d2, d5 * d2 - d1 * d6, d3 * d6 - d5 * d4
        if d3 >= 0 and d4 <= d3:
            bary = (0.0, 1.0, 0.0)
        elif d6 >= 0 and d5 <= d6:
            bary = (0.0, 0.0, 1.0)
        elif vc <= 0 and d1 >= 0 and d3 <= 0:
            t = d1 / (d1 - d3) if d1 != d3 else 0.0
            bary = (1 - t, t, 0.0)
        elif vb <= 0 and d2 >= 0 and d6 <= 0:
            t = d2 / (d2 - d6) if d2 != d6 else 0.0
            bary = (1 - t, 0.0, t)
        elif va <= 0 and (d4 - d3) >= 0 and (d5 - d6) >= 0:
            t = (d4 - d3) / ((d4 - d3) + (d5 - d6)) if (d4 - d3) + (d5 - d6) else 0.0
            bary = (0.0, 1 - t, t)
        else:
            denom = va + vb + vc
            v, w = (vb / denom, vc / denom) if denom else (0.0, 0.0)
            bary = (1 - v - w, v, w)
    q = tuple(bary[0] * a[k] + bary[1] * b[k] + bary[2] * c[k] for k in range(3))
    d = _sub(p, q)
    return _dot(d, d), bary


def closest_on_triangles(p, corners):
    """closest_on_triangle for many triangles at once (corners: (n, 3, 3) array of
    a, b, c), with its float operations and branch order: (squared distances,
    barycentric (n, 3))."""
    corners = np.asarray(corners, dtype=np.float64)
    d, b0, b1, b2 = _closest(p, *(np.ascontiguousarray(corners[:, i // 3, i % 3]) for i in range(9)))
    return d, np.stack((b0, b1, b2), axis=1)


def _closest_non_vertex(idx_r, d1, d2, d3, d4, d5, d6, b0, b1, b2) -> None:
    d1r = d1.ravel()[idx_r]
    d2r = d2.ravel()[idx_r]
    d3r = d3.ravel()[idx_r]
    d4r = d4.ravel()[idx_r]
    d5r = d5.ravel()[idx_r]
    d6r = d6.ravel()[idx_r]
    b0f, b1f, b2f = b0.ravel(), b1.ravel(), b2.ravel()
    vc, vb, va = d1r * d4r - d3r * d2r, d5r * d2r - d1r * d6r, d3r * d6r - d5r * d4r
    m4 = (vc <= 0) & (d1r >= 0) & (d3r <= 0)
    if m4.any():
        d1c, d3c = d1r[m4], d3r[m4]
        t3 = np.divide(d1c, d1c - d3c, out=np.zeros_like(d1c), where=d1c != d3c)
        i4 = idx_r[m4]
        b0f[i4], b1f[i4] = 1.0 - t3, t3
    rem_r = ~m4
    m5 = rem_r & (vb <= 0) & (d2r >= 0) & (d6r <= 0)
    if m5.any():
        d2c, d6c = d2r[m5], d6r[m5]
        t4 = np.divide(d2c, d2c - d6c, out=np.zeros_like(d2c), where=d2c != d6c)
        i5 = idx_r[m5]
        b0f[i5], b2f[i5] = 1.0 - t4, t4
        rem_r &= ~m5
    e, f = d4r - d3r, d5r - d6r
    m6 = rem_r & (va <= 0) & (e >= 0) & (f >= 0)
    if m6.any():
        ec, fc = e[m6], f[m6]
        ef = ec + fc
        t5 = np.divide(ec, ef, out=np.zeros_like(ec), where=ef != 0)
        i6 = idx_r[m6]
        b1f[i6], b2f[i6] = 1.0 - t5, t5
        rem_r &= ~m6
    if rem_r.any():
        vac, vbc, vcc = va[rem_r], vb[rem_r], vc[rem_r]
        denom = vac + vbc + vcc
        v = np.divide(vbc, denom, out=np.zeros_like(vac), where=denom != 0)
        w = np.divide(vcc, denom, out=np.zeros_like(vac), where=denom != 0)
        i7 = idx_r[rem_r]
        b0f[i7], b1f[i7], b2f[i7] = 1.0 - v - w, v, w


def _closest(p, ax, ay, az, bx, by, bz, cx, cy, cz, edges=None):
    """closest_on_triangle over component arrays: (squared distance, barycentric u, v, w)."""
    px, py, pz = p
    if edges is None:
        abx, aby, abz, acx, acy, acz = bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az
    else:
        abx, aby, abz, acx, acy, acz = edges
    apx, apy, apz = px - ax, py - ay, pz - az
    d1 = abx * apx + aby * apy + abz * apz
    d2 = acx * apx + acy * apy + acz * apz
    bpx, bpy, bpz = px - bx, py - by, pz - bz
    d3 = abx * bpx + aby * bpy + abz * bpz
    d4 = acx * bpx + acy * bpy + acz * bpz
    cpx, cpy, cpz = px - cx, py - cy, pz - cz
    d5 = abx * cpx + aby * cpy + abz * cpz
    d6 = acx * cpx + acy * cpy + acz * cpz
    # Disjoint Voronoi masks in exact branch priority order (vertex A -> B -> C -> AB -> AC -> BC -> interior).
    # Compute vc/vb/va only on non-vertex pairs (~50%) and divisions only on active edge/interior pairs.
    b0 = np.zeros_like(d1)
    b1 = np.zeros_like(d1)
    b2 = np.zeros_like(d1)
    m1 = (d1 <= 0) & (d2 <= 0)
    if m1.any():
        b0[m1] = 1.0
    rem = ~m1
    m2 = rem & (d3 >= 0) & (d4 <= d3)
    if m2.any():
        b1[m2] = 1.0
        rem &= ~m2
    m3 = rem & (d6 >= 0) & (d5 <= d6)
    if m3.any():
        b2[m3] = 1.0
        rem &= ~m3
    idx_r = np.flatnonzero(rem)
    if len(idx_r):
        _closest_non_vertex(idx_r, d1, d2, d3, d4, d5, d6, b0, b1, b2)
    dx = px - (b0 * ax + b1 * bx + b2 * cx)
    dy = py - (b0 * ay + b1 * by + b2 * cy)
    dz = pz - (b0 * az + b1 * bz + b2 * cz)
    return dx * dx + dy * dy + dz * dz, b0, b1, b2


def _tri_arrays(f) -> tuple:
    """(corner components ax..cz, edge components abx..acz, normal components nx..nz) of a
    HostField's triangles as arrays, made once."""
    cached = f.__dict__.get("_tri_arrays")
    if cached is None or cached[0] != len(f.tris):
        corners = np.array([t[0] for t in f.tris], dtype=np.float64).reshape(-1, 3, 3)
        normals = np.array([t[2] for t in f.tris], dtype=np.float64).reshape(-1, 3)
        c9 = tuple(np.ascontiguousarray(corners[:, i // 3, i % 3]) for i in range(9))
        edges = (c9[3] - c9[0], c9[4] - c9[1], c9[5] - c9[2], c9[6] - c9[0], c9[7] - c9[1], c9[8] - c9[2])
        cached = f._tri_arrays = (
            len(f.tris),
            c9,
            tuple(np.ascontiguousarray(normals[:, i]) for i in range(3)),
            edges,
        )
    return cached[1], cached[2], cached[3]


class Uv1Field:
    """The host's UV1 (decal-atlas) triangles of one entry's MODL part 0, in
    coordinates normalised by the host car box, grouped for lookups by
    (panel pair, material), material class and all."""

    def __init__(
        self,
        tris,
        box: Box,
        lamp_tris: set[int] | frozenset[int] | None = None,
        decal_alpha: np.ndarray | None = None,
        decal_blue: np.ndarray | None = None,
    ):
        self.box = box
        self.tris = tris  # (normalised a, b, c), (uv a, b, c), pair, material, local, unit normal
        self.groups: dict[tuple, Grid] = {}
        keys = defaultdict(list)
        lamp_set = lamp_tris or ()
        lamp_candidates: list[int] = []
        # Charts: triangles joined through vertices with the same position and UV1.
        parent = list(range(len(tris)))

        def find(n):
            while parent[n] != n:
                parent[n] = parent[parent[n]]
                n = parent[n]
            return n

        owner: dict = {}
        r4 = round
        for n, t in enumerate(tris):
            p0, p1, p2 = t[0]
            u0, u1, u2 = t[1]
            for p, uv in ((p0, u0), (p1, u1), (p2, u2)):
                key = (r4(p[0], 4), r4(p[1], 4), r4(p[2], 4), r4(uv[0], 4), r4(uv[1], 4))
                prev = owner.get(key)
                if prev is not None:
                    parent[find(n)] = find(prev)
                else:
                    owner[key] = n
        self.chart = [find(n) for n in range(len(tris))]
        # Charts sampling 00122b6db3fa1227's bordered broken-lamp shatter tile are kept for
        # lit-lamp queries (`lamp_p`/`lamp`) and excluded from non-lamp body groups
        # (`pm`/`pc`/`m`/`c`) so paint/decals on synthetic panels (e.g. pop-up headlamps)
        # never inherit host headlamp reflector shatter blobs (issue #916).
        shatter_charts = _shatter_charts(tris, self.chart, decal_blue, decal_alpha)
        for n, t in enumerate(tris):
            uvs = t[1]
            # Triangles whose UV1 collapses to one texel are the surfaces
            # vanilla never scratches: hidden faces, and on the outside everything above
            # the waist (pillars, window frames, roof; host 239: all paint above 1.0 m),
            # all on one clean texel in a corner of the atlas. They are candidates like
            # the rest (kept back for a last resort, the X6 M's upper doors and roof would
            # take the nearest scratch tile, clamped at its edge into long streaks).
            # _split_seams keeps a triangle from spanning the clean texel and a tile.
            u0, u1, u2 = uvs
            if (
                not (-0.01 <= u0[0] <= 1.01 and -0.01 <= u0[1] <= 1.01)
                or not (-0.01 <= u1[0] <= 1.01 and -0.01 <= u1[1] <= 1.01)
                or not (-0.01 <= u2[0] <= 1.01 and -0.01 <= u2[1] <= 1.01)
            ):
                # Tiled UV1 (vanilla interiors' GLOBAL_LOD_Chrome runs to -4..5): not the
                # panel atlas layout.
                keys[("tiled",)].append(n)
                continue
            if self.chart[n] not in shatter_charts:
                keys[("pm", t[2], t[3])].append(n)
                keys[("pc", t[2], t[4])].append(n)
                keys[("m", t[3])].append(n)
                keys[("c", t[4])].append(n)
            keys[("all",)].append(n)
            if n in lamp_set:
                lamp_candidates.append(n)
        for n in _shatter_lamp_tris(tris, self.chart, lamp_candidates, decal_alpha):
            keys[("lamp_p", tris[n][2])].append(n)
            keys[("lamp",)].append(n)
        for n in keys[("all",)]:
            keys[("chart", self.chart[n])].append(n)
        centroids = [
            (
                sum((t0[0][0], t0[1][0], t0[2][0])) / 3,
                sum((t0[0][1], t0[1][1], t0[2][1])) / 3,
                sum((t0[0][2], t0[1][2], t0[2][2])) / 3,
            )
            for t in tris
            for t0 in (t[0],)
        ]
        for key, ns in keys.items():
            self.groups[key] = Grid([centroids[n] for n in ns], ns, cell=0.06)

    @staticmethod
    def read(stream, vehc, mask: int, local_materials: set) -> Uv1Field | None:
        mesh = load_mesh(stream, vehc)
        vb_cache: dict = {}
        chunks_pts: list[np.ndarray] = []
        meta: list[tuple] = []  # (uvs_list, s9_list | None, material, is_local, nx, ny, nz)
        for lod in mesh.parts[0].lods:
            if lod.mask != mask:
                continue
            for n in lod.submodels:
                sub = mesh.submodels[n]
                vb = mesh.vertex_buffers[sub.vertex_buffer]
                cached = vb_cache.get(vb.uid)
                if cached is None:
                    e8 = vb.element(8)
                    if e8 is None or e8.components != 4:
                        cached = False
                    else:
                        pos = vm.element_array(vb, vb.elements[0])[:, :3].astype(np.float64) * vm.POSITION_SCALE
                        uv1 = vm.element_array(vb, e8)[:, 2:4].astype(np.float64)
                        e9 = vb.element(9)
                        if e9 is not None:
                            s9_all = vm.element_array(vb, e9)
                            arr9 = s9_all[:, :2]
                            arr9_light = s9_all[:, 2]
                        else:
                            arr9 = arr9_light = None
                        cached = (pos, uv1, arr9, arr9_light)
                    vb_cache[vb.uid] = cached
                if cached is False:
                    continue
                pos, uv1, arr9, arr9_light = cached
                tris = vm.submodel_tris(mesh, sub)
                if not len(tris):
                    continue
                tp = pos[tris]  # (T, 3, 3)
                ab = tp[:, 1] - tp[:, 0]
                ac = tp[:, 2] - tp[:, 0]
                cx = ab[:, 1] * ac[:, 2] - ab[:, 2] * ac[:, 1]
                cy = ab[:, 2] * ac[:, 0] - ab[:, 0] * ac[:, 2]
                cz = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
                ln = np.sqrt(cx * cx + cy * cy + cz * cz)
                ok = ln > 1e-12
                if not ok.any():
                    continue
                tris_ok = tris[ok]
                chunks_pts.append(tp[ok])
                ln_ok = ln[ok]
                lit_tri = (
                    (arr9_light[tris_ok] > 0).any(axis=1).tolist()
                    if (arr9_light is not None and mask in (4, 2) and sub.material not in _SHARED_DECAL_MATS)
                    else None
                )
                meta.append(
                    (
                        uv1[tris_ok].tolist(),
                        arr9[tris_ok[:, 0]].tolist() if arr9 is not None else None,
                        sub.material,
                        sub.material in local_materials,
                        lit_tri,
                        (cx[ok] / ln_ok).tolist(),
                        (cy[ok] / ln_ok).tolist(),
                        (cz[ok] / ln_ok).tolist(),
                    )
                )
        if not chunks_pts:
            return None
        all_pts = np.concatenate(chunks_pts, axis=0)  # (N, 3, 3)
        flat_pts = all_pts.reshape(-1, 3)
        lo = tuple(flat_pts.min(axis=0).tolist())
        hi = tuple(flat_pts.max(axis=0).tolist())
        box = Box(lo, hi)
        c_arr = np.array(box.centre, dtype=np.float64)
        hs_arr = np.array(box.size, dtype=np.float64) / 2.0
        norm_pts = ((all_pts - c_arr) / hs_arr).tolist()
        out_tris, lamp_tris = Uv1Field._build_uv1_tris(norm_pts, meta)
        ba = _decal_ba(stream)
        decal_blue, decal_alpha = ba if ba is not None else (None, None)
        return Uv1Field(out_tris, box, lamp_tris=lamp_tris, decal_alpha=decal_alpha, decal_blue=decal_blue)

    @staticmethod
    def _build_uv1_tris(norm_pts: list, meta: list) -> tuple[list, set[int]]:
        """Build the general UV1 triangle list (100% untouched for paint/chassis/shared/unlit)
        and the dedicated index set of host lit-lamp triangles (s9.byte2 > 0 on non-shared
        Lights materials) for broken-lamp UV1 lookups."""
        out_tris = []
        lamp_tris: set[int] = set()
        offset = 0
        for uvs_list, s9_list, mat, is_loc, lit_tri, nx, ny, nz in meta:
            m = len(uvs_list)
            pts_slice = norm_pts[offset : offset + m]
            offset += m
            s9_iter = s9_list if s9_list is not None else [(0, 0)] * m
            for i, (p, u, s, x, y, z) in enumerate(zip(pts_slice, uvs_list, s9_iter, nx, ny, nz, strict=True)):
                if lit_tri is not None and lit_tri[i]:
                    lamp_tris.add(len(out_tris))
                out_tris.append(
                    (
                        ((p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2])),
                        [(u[0][0], u[0][1]), (u[1][0], u[1][1]), (u[2][0], u[2][1])],
                        (s[0], s[1]),
                        mat,
                        is_loc,
                        (x, y, z),
                    )
                )
        return out_tris, lamp_tris

    def lookup(
        self,
        q,
        pair,
        material: bytes,
        local: bool,
        any_panel: bool = False,
        normal=None,
        chart: int | None = None,
        *,
        lamp: bool = False,
    ):
        """(UV1, chart) at normalised point q from the nearest host triangle
        facing the same way (`normal`, car space): same panel and material, else
        same panel and material class, else same class; only `chart` if given.
        When `lamp` is True (vertices with s9.byte2 > 0), prefers the dedicated
        host lit-lamp triangle pool so broken-lamp UV1 never drifts onto paint
        or non-lamp Lights trims."""
        for key in self._keys(pair, material, local, any_panel, chart, lamp=lamp):
            grid = self.groups.get(key)
            if grid is None:
                continue
            best = None
            for _, n in grid.nearest(q, 16):
                t = self.tris[grid.values[n]]
                d, bary = closest_on_triangle(q, *t[0])
                score = math.sqrt(d) + (FACING_WEIGHT * (1 - _dot(normal, t[5])) if normal else 0.0)
                if best is None or score < best[0]:
                    best = (score, bary, t[1], self.chart[grid.values[n]])
            if best is not None:
                bary, uvs = best[1], best[2]
                return (
                    (sum(bary[k] * uvs[k][0] for k in range(3)), sum(bary[k] * uvs[k][1] for k in range(3))),
                    best[3],
                )
        return None

    @staticmethod
    def _keys(pair, material: bytes, local: bool, any_panel: bool, chart: int | None, *, lamp: bool = False) -> list:
        """The groups lookup tries, in order."""
        lamp_keys = (([] if any_panel else [("lamp_p", pair)]) + [("lamp",)]) if lamp else []
        return (
            ([("chart", chart)] if chart is not None else [])
            + lamp_keys
            + ([] if any_panel else [("pm", pair, material), ("pc", pair, local)])
            + [("m", material), ("c", local), ("all",), ("tiled",)]
        )

    def _lookup_group_accel(self, idx: list[int], q_pts, has_pts, nrm_pts, tri, lens, out: list, slow: list) -> bool:
        from dsfforza import _accel

        fast = _accel.uv1_lookup(self._arrays[4], q_pts, has_pts, nrm_pts, tri, lens, FACING_WEIGHT)
        if fast is None:
            return False
        wu_a, wv_a, wtri_a, bad_a = fast
        charts = self.chart
        wu_l, wv_l, wt_l = wu_a.tolist(), wv_a.tolist(), wtri_a.tolist()
        if bad_a.any():
            for m, i in enumerate(idx):
                if bad_a[m]:
                    slow.append(i)
                else:
                    out[i] = ((wu_l[m], wv_l[m]), charts[wt_l[m]])
        else:
            for i, u_val, v_val, n in zip(idx, wu_l, wv_l, wt_l, strict=True):
                out[i] = ((u_val, v_val), charts[n])
        return True

    def _lookup_group(self, grid: Grid, items, idx: list[int], corners, edges, tnormals, tuvs, out: list, slow: list):
        tu0, tu1, tu2, tv0, tv1, tv2 = tuvs
        pts_list = [items[i][0] for i in idx]
        _, n_idx, lens = grid.nearest_arrays(pts_list, 16)
        values_arr = grid.__dict__.get("_values_arr")
        if values_arr is None:
            values_arr = np.array(grid.values, dtype=np.intp)
            grid._values_arr = values_arr
        tri = values_arr[n_idx]
        m_pts = len(idx)
        q_pts = np.array(pts_list, dtype=np.float64).reshape(-1, 3)
        normals = [items[i][5] for i in idx]
        has_pts = np.array([bool(n) for n in normals])
        nrm_pts = np.array([n if n else (0.0, 0.0, 0.0) for n in normals], dtype=np.float64).reshape(-1, 3)
        if self._lookup_group_accel(idx, q_pts, has_pts, nrm_pts, tri, lens, out, slow):
            return
        k0 = int(lens[0])
        if (lens == k0).all():
            tri2 = tri.reshape(m_pts, k0)
            d, b0, b1, b2 = _closest(
                (q_pts[:, 0:1], q_pts[:, 1:2], q_pts[:, 2:3]),
                *(c[tri2] for c in corners),
                edges=tuple(e[tri2] for e in edges),
            )
            dot = (
                nrm_pts[:, 0:1] * tnormals[0][tri2]
                + nrm_pts[:, 1:2] * tnormals[1][tri2]
                + nrm_pts[:, 2:3] * tnormals[2][tri2]
            )
            score = np.sqrt(d) + np.where(has_pts[:, None], FACING_WEIGHT * (1 - dot), 0.0)
            bad = ~np.isfinite(score).all(axis=1)
            rows = np.arange(m_pts)
            win_col = np.argmin(np.where(np.isfinite(score), score, np.inf), axis=1)
            win_g = rows
            win_tri = tri2[rows, win_col]
            wb0, wb1, wb2 = b0[rows, win_col], b1[rows, win_col], b2[rows, win_col]
        else:
            g = np.repeat(np.arange(m_pts), lens)
            q = q_pts[g]
            has = has_pts[g]
            nrm = nrm_pts[g]
            d, b0, b1, b2 = _closest(
                (q[:, 0], q[:, 1], q[:, 2]),
                *(c[tri] for c in corners),
                edges=tuple(e[tri] for e in edges),
            )
            dot = nrm[:, 0] * tnormals[0][tri] + nrm[:, 1] * tnormals[1][tri] + nrm[:, 2] * tnormals[2][tri]
            score = np.sqrt(d) + np.where(has, FACING_WEIGHT * (1 - dot), 0.0)
            first = (np.cumsum(lens) - lens).astype(np.intp, copy=False)
            bad = np.bincount(g, weights=(~np.isfinite(score)).astype(np.float64), minlength=m_pts) > 0
            low = np.minimum.reduceat(np.where(np.isfinite(score), score, 0.0), first)
            at = np.flatnonzero(score == low[g])
            _, firsts = np.unique(g[at], return_index=True)
            win_pos = at[firsts]
            win_g = g[win_pos]
            win_tri = tri[win_pos]
            wb0, wb1, wb2 = b0[win_pos], b1[win_pos], b2[win_pos]
        from dsfforza.formats.carbin import _neumaier3

        wu = _neumaier3(wb0 * tu0[win_tri], wb1 * tu1[win_tri], wb2 * tu2[win_tri]).tolist()
        wv = _neumaier3(wb0 * tv0[win_tri], wb1 * tv1[win_tri], wb2 * tv2[win_tri]).tolist()
        charts = self.chart
        if bad.any():
            win_map = dict(zip(win_g.tolist(), zip(wu, wv, win_tri.tolist(), strict=True), strict=True))
            for m, i in enumerate(idx):
                if bad[m]:
                    slow.append(i)
                    continue
                u_val, v_val, n = win_map[m]
                out[i] = ((u_val, v_val), charts[n])
        else:
            for m, u_val, v_val, n in zip(win_g.tolist(), wu, wv, win_tri.tolist(), strict=True):
                out[idx[m]] = ((u_val, v_val), charts[n])

    def _ensure_arrays(self):
        arrays = self.__dict__.get("_arrays")
        if arrays is None:
            corners = np.array([t[0] for t in self.tris], dtype=np.float64).reshape(-1, 3, 3)
            normals = np.array([t[5] for t in self.tris], dtype=np.float64).reshape(-1, 3)
            uvs = np.array([t[1] for t in self.tris], dtype=np.float64).reshape(-1, 3, 2)
            c9 = tuple(np.ascontiguousarray(corners[:, i // 3, i % 3]) for i in range(9))
            edges = (c9[3] - c9[0], c9[4] - c9[1], c9[5] - c9[2], c9[6] - c9[0], c9[7] - c9[1], c9[8] - c9[2])
            corners_p = np.ascontiguousarray(corners.reshape(-1, 9), dtype=np.float64)
            edges_p = np.ascontiguousarray(np.column_stack(edges), dtype=np.float64)
            normals_p = np.ascontiguousarray(normals, dtype=np.float64)
            tuvs_p = np.ascontiguousarray(
                np.column_stack([uvs[:, k, a] for a in range(2) for k in range(3)]), dtype=np.float64
            )
            arrays = (
                c9,
                edges,
                tuple(np.ascontiguousarray(normals[:, i]) for i in range(3)),
                tuple(np.ascontiguousarray(uvs[:, k, a]) for a in range(2) for k in range(3)),
                (corners_p, edges_p, normals_p, tuvs_p),
            )
            self._arrays = arrays
            self._chart_arr = np.asarray(self.chart, dtype=np.int32)
            self._centroids = np.ascontiguousarray(
                (corners[:, 0, :] + corners[:, 1, :] + corners[:, 2, :]) / 3.0, dtype=np.float64
            )
        return arrays

    def resolve_group(
        self,
        pair,
        material: bytes,
        *,
        local: bool,
        any_panel: bool = False,
        chart: int | None = None,
        lamp: bool = False,
    ):
        """Return the first non-empty group key for this query signature, or None (cached)."""
        cache = self.__dict__.get("_group_cache")
        if cache is None:
            cache = self._group_cache = {}
        ckey = (pair, material, local, any_panel, chart, lamp)
        if ckey in cache:
            return cache[ckey]
        res = None
        for key in self._keys(pair, material, local, any_panel, chart, lamp=lamp):
            grid = self.groups.get(key)
            if grid is not None and grid.points:
                res = key
                break
        cache[ckey] = res
        return res

    def lookup_group_arrays(
        self,
        key,
        q_pts: np.ndarray,
        nrm_pts: np.ndarray,
        has_pts: np.ndarray,
        pair,
        material: bytes,
        *,
        local: bool,
        any_panel: bool = False,
        chart: int | None = None,
        lamp: bool = False,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Array-native UV1 lookup for a single resolved group `key`: returns (uv_arr (M, 2) f64,
        chart_arr (M,) i32, valid_mask (M,) bool) without Python tuple keys."""
        m_pts = len(q_pts)
        if not m_pts or key is None:
            return (
                np.empty((m_pts, 2), dtype=np.float64),
                np.full(m_pts, -1, dtype=np.int32),
                np.zeros(m_pts, dtype=bool),
            )
        from dsfforza import _accel
        from dsfforza.convert.damage.core import NEAREST_SLACK

        grid = self.groups[key]
        _corners, _edges, _tnormals, _tuvs, accel_data = self._ensure_arrays()
        values_arr = grid.__dict__.get("_values_arr")
        if values_arr is None:
            values_arr = np.array(grid.values, dtype=np.int64)
            grid._values_arr = values_arr
        fast = None
        if len(values_arr) <= 128:
            fast = _accel.uv1_lookup_direct(
                self._centroids, values_arr, accel_data, q_pts, has_pts, nrm_pts, 16, NEAREST_SLACK, FACING_WEIGHT
            )
        if fast is None:
            handle = grid.accel_handle(pts_arr=self._centroids[values_arr] if grid._accel_handle is None else None)
            if handle is not None:
                fast = _accel.uv1_lookup_handle(
                    handle, values_arr, accel_data, q_pts, has_pts, nrm_pts, 16, NEAREST_SLACK, FACING_WEIGHT
                )
        if fast is None:
            _, n_idx, lens = grid.nearest_arrays(q_pts, 16)
            tri = values_arr[n_idx]
            fast = _accel.uv1_lookup(accel_data, q_pts, has_pts, nrm_pts, tri, lens, FACING_WEIGHT)
        if fast is not None:
            wu_a, wv_a, wtri_a, bad_a = fast
            uv_out = np.empty((m_pts, 2), dtype=np.float64)
            uv_out[:, 0] = wu_a
            uv_out[:, 1] = wv_a
            ch_out = self._chart_arr[wtri_a].copy()
            valid = np.ones(m_pts, dtype=bool)
            if bad_a.any():
                for m in np.flatnonzero(bad_a).tolist():
                    q_t = tuple(q_pts[m].tolist())
                    n_t = tuple(nrm_pts[m].tolist()) if has_pts[m] else None
                    hit = self.lookup(q_t, pair, material, local, any_panel, n_t, chart, lamp=lamp)
                    if hit is None:
                        valid[m] = False
                        ch_out[m] = -1
                    else:
                        uv_out[m, 0], uv_out[m, 1] = hit[0]
                        ch_out[m] = hit[1]
            return uv_out, ch_out, valid
        # Non-accel fallback via existing lookup_many.
        items = [
            (
                tuple(q_pts[m].tolist()),
                pair,
                material,
                local,
                any_panel,
                tuple(nrm_pts[m].tolist()) if has_pts[m] else None,
                chart,
                lamp,
            )
            for m in range(m_pts)
        ]
        res = self.lookup_many(items)
        uv_out = np.empty((m_pts, 2), dtype=np.float64)
        ch_out = np.full(m_pts, -1, dtype=np.int32)
        valid = np.zeros(m_pts, dtype=bool)
        for m, hit in enumerate(res):
            if hit is not None:
                uv_out[m, 0], uv_out[m, 1] = hit[0]
                ch_out[m] = hit[1]
                valid[m] = True
        return uv_out, ch_out, valid

    def lookup_many(self, items) -> list:
        """lookup for many (q, pair, material, local, any_panel, normal, chart) at
        once, with the same result for each. lookup's result comes from the first
        group it has that has points: the candidates are that group's 16 nearest
        (Grid.nearest_many), each scored as lookup does (_closest, the same floats
        as closest_on_triangle), and the first lowest score in nearest's order wins
        (lookup keeps a best only on a strictly lower score). The winner's
        barycentric coordinates and UV1 are lookup's own code. An item with a
        non-finite score goes to lookup."""
        out: list = [None] * len(items)
        by_group = defaultdict(list)
        resolve = self.resolve_group
        for i, item in enumerate(items):
            _, pair, material, local, any_panel, _, chart = item[:7]
            lamp = bool(item[7]) if len(item) > 7 else False
            key = resolve(pair, material, local=local, any_panel=any_panel, chart=chart, lamp=lamp)
            if key is not None:
                by_group[key].append(i)
        if not by_group:
            return out
        corners, edges, tnormals, tuvs, _ = self._ensure_arrays()
        slow: list[int] = []
        for key, idx in by_group.items():
            self._lookup_group(self.groups[key], items, idx, corners, edges, tnormals, tuvs, out, slow)
        for i in slow:
            it = items[i]
            out[i] = self.lookup(*it[:7], lamp=bool(it[7]) if len(it) > 7 else False)
        return out


def s9_pair(vb, index: int) -> tuple[int, int]:
    """Semantic 9 bytes 0, 1 (panel transform, panel data) of a vertex; (0, 0),
    the chassis, for buffers without semantic 9 (some vanilla interiors, e.g.
    173 and 184, have 32-byte buffers without it)."""
    e9 = vb.element(9)
    if e9 is None:
        return (0, 0)
    s9 = vb.read(e9, index)
    return (s9[0], s9[1])


def stored_normal(buf, at: int):
    """Unit normal from semantic 5 bytes 0, 1 at `at` (as the shader decodes them)."""
    a0, a1 = _angles_of(buf[at], buf[at + 1])
    return _normal_of(a0, a1)


def local_materials(stream, vehc) -> set:
    """Material UIDs an entry's own DRSP defines (the rest are SSIC shared ones)."""
    return {
        payload(stream, child(e, "MAHE"))[:8] for e in child(child(vehc, "MDXN"), "DRSP").children if e.tag == "MACO"
    }
