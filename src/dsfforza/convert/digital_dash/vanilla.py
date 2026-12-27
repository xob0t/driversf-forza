"""Vanilla Volt digital-dial templates, DDS encoding, and needle-layout vertex packing."""

from __future__ import annotations

import struct

import numpy as np

from dsfforza.convert.digital_dash.model import (
    DDS_CAPS_SRGB,
    VANILLA_MATERIAL,
    VANILLA_STRIDE,
    DigitalPlan,
)


def dxt5_dds(width: int, height: int, rgba: bytes | bytearray, template: bytes | None = None) -> bytes:
    """A single-mip sRGB DXT5 DDS (the vanilla digital textures are DXT5/DXT1 with
    dwCaps bit 15 = 0x8000 set so Driver.exe enables D3DSAMP_SRGBTEXTURE; a single mip
    is never dropped by texture-quality and keeps cells and bar columns from bleeding)."""
    from dsfforza.formats.dds import dds_file

    raw = bytearray(dds_file(rgba, width, height, 1, template))
    (caps,) = struct.unpack_from("<I", raw, 0x6C)
    struct.pack_into("<I", raw, 0x6C, caps | DDS_CAPS_SRGB)
    return bytes(raw)


_VANILLA: dict = {}  # id(stream) -> (the stream, so its id stays its own; its MACO)
_VANILLA_VB: dict = {}  # id(stream) -> (the stream; its VXCK)


def _volt_first(stream, entries):
    """Order root entries with the vanilla Volt interior (spool 1250, kind 1) first so
    lazy CHNK loading doesn't materialize ~148 unrelated vehicles before finding VANILLA_MATERIAL."""
    from dsfforza.build import clone_vehicle as cv

    hint = None
    try:
        for sid, index, kind in cv.sslp_records(stream, entries):
            if sid == 1250 and kind == 1 and 0 <= index < len(entries):
                hint = index
                break
    except (ValueError, KeyError, StopIteration):
        hint = None
    if hint is None:
        return entries
    return [entries[hint], *(e for i, e in enumerate(entries) if i != hint)]


def vanilla_buffer(stream):
    """The VXCK the vanilla Volt draws its digital dials from: its vertex declaration
    (no normal) is the one the digital-dials shaders are drawn with."""
    hit = _VANILLA_VB.get(id(stream))
    if hit is None or hit[0] is not stream:
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.formats import chnk
        from dsfforza.formats.vehicle_mesh import child

        root = chnk.read_root(stream)
        vb, found = None, None
        for e in _volt_first(stream, root.entries):
            for _, c in chnk.walk([e]):
                if c.tag == "SBMC" and c.is_chunk:
                    d = dm.current(stream, child(c, "SBBH"))
                    if d[8:16] == VANILLA_MATERIAL:
                        vb = d[16:24]
            if vb is not None:
                for _, c in chnk.walk([e]):
                    if c.tag == "VXCK" and c.is_chunk and dm.current(stream, child(c, "VXHD"))[:8] == vb:
                        found = c
                break
        if found is None:
            raise ValueError("the vanilla Volt's digital-dials buffer is not in the source archive")
        _VANILLA_VB.clear()  # one source archive at a time
        hit = _VANILLA_VB[id(stream)] = (stream, found)
    return hit[1]


def vanilla_material(stream):
    """The vanilla Volt digital MACO (Entry) and its TEXC, from the source archive."""
    hit = _VANILLA.get(id(stream))
    if hit is None or hit[0] is not stream:
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.formats import chnk

        root = chnk.read_root(stream)
        found = None
        for e in _volt_first(stream, root.entries):
            for _, c in chnk.walk([e]):
                if c.tag == "MACO" and c.is_chunk and dm.material_info(stream, c)["uid"] == VANILLA_MATERIAL:
                    found = c
                    break
            if found is not None:
                break
        if found is None:
            raise ValueError("vanilla digital material e012cc80f0aa8829 (Volt) not in the source archive")
        _VANILLA.clear()
        hit = _VANILLA[id(stream)] = (stream, found)
    return hit[1]


def _position_w(q, layer_count):
    if q.slot[0] < 0:
        return q.slot[0]
    if len(q.uvs[0]) == 4:
        # The first 128² negative values encode bare layer ranges. A
        # digit that also samples layers needs its DigiData channel and
        # the layer count (minus one) instead. See FORZA_Dashboard VS.
        channel = (q.slot[0] - 1) * 4 + q.slot[1]
        return -(128 * 128 + channel * 128 + layer_count)
    return 4096  # original Volt POSITION.w


def _vertices_stride16(plan: DigitalPlan, place) -> tuple[list[bytes], list[tuple[int, int, int]]]:
    """Fast path for `vertices()` at VANILLA_STRIDE (16 bytes, no normal)."""
    from dsfforza.convert import forza2dsf

    n_layers = len(plan.layers)
    active = []
    total_v = 0
    for q in plan.quads:
        q_tris = q.triangles()
        if not q_tris:
            continue
        nc = len(q.corners)
        active.append((q, q_tris, total_v, nc))
        total_v += nc
    if not active:
        return [], []
    pscale = forza2dsf.POSITION_SCALE
    pts = np.asarray([p for q, _q_tris, _off, _nc in active for p in q.corners], dtype=np.float64)
    counts = np.asarray([nc for _q, _q_tris, _off, nc in active], dtype=np.intp)
    w_vals = np.empty(len(active), dtype=np.int16)
    uv_rows: list[tuple[float, float, float, float]] = []
    uv_extend = uv_rows.extend
    filter_cells = plan.filter_cells
    plan_w = plan.width
    for qi, (q, _q_tris, _off, _nc) in enumerate(active):
        marker = _position_w(q, n_layers)
        if marker < 0:  # GPCH 163 and 157 both ignore position.w
            w_vals[qi] = marker
            uv_extend(q.uvs)
        else:
            # Positive short4.w is unused by Volt. For bounded HD fetches
            # store the width there and one normalised boundary in the
            # fractional part of comp. Truncation still selects the same
            # DigiData channel. Columns are BC3-aligned (4/2048 is exact
            # even at half-float comp 3), artwork height is on comp 0.
            width, edge = filter_cells.get(q.slot, (4096, 0))
            w_vals[qi] = width
            g0 = float(q.slot[0])
            g1 = float(q.slot[1]) + edge / plan_w
            uv_extend((u[0], u[1], g0, g1) for u in q.uvs)
    w_col = np.repeat(w_vals, counts)
    uv4 = np.asarray(uv_rows, dtype=np.float64)
    p_fn = getattr(place, "points_array", None)
    pp = p_fn(pts) if p_fn is not None else np.asarray([place.point(p) for p in pts.tolist()], dtype=np.float64)
    rec = np.empty(total_v, dtype=[("p", "<i2", 3), ("w", "<i2"), ("u", "<f2", 4)])
    rec["p"] = np.clip(np.rint(pp * pscale), -32768.0, 32767.0).astype("<i2")
    rec["w"] = w_col
    rec["u"] = uv4.astype("<f2")
    v16 = rec.view("V16")
    _, first, inv = np.unique(v16, return_index=True, return_inverse=True)
    order = np.argsort(first)
    rank = np.empty(len(first), dtype=np.intp)
    rank[order] = np.arange(len(first), dtype=np.intp)
    vidx = rank[inv].tolist()
    uniq_bytes = v16[first[order]].tobytes()
    verts = [uniq_bytes[i : i + 16] for i in range(0, len(uniq_bytes), 16)]
    tris: list[tuple[int, int, int]] = []
    t_append = tris.append
    for q, q_tris, off, _nc in active:
        single = q.single_sided
        for i, j, k in q_tris:
            ai, bi, ci = vidx[off + i], vidx[off + j], vidx[off + k]
            if ai in (bi, ci) or bi == ci:
                continue
            t_append((ai, bi, ci))
            if not single:
                t_append((ai, ci, bi))
    return verts, tris


def vertices(plan: DigitalPlan, place, stride: int) -> tuple[list[bytes], list[tuple[int, int, int]]]:
    """Needle-layout vertices (deduplicated) and triangles for the plan's quads.

    Quads marked `single_sided` are already oriented towards the eye (matching
    VANILLA_MATERIAL's `rs_cullmode = 1`, D3DCULL_CCW); others stay double-sided.
    """
    if stride == VANILLA_STRIDE:
        return _vertices_stride16(plan, place)
    from dsfforza.convert import cockpit

    verts: list[bytes] = []
    seen: dict[bytes, int] = {}
    tris: list[tuple[int, int, int]] = []
    for q in plan.quads:
        q_tris = q.triangles()
        if not q_tris:
            continue
        a, b, c = (q.corners[i] for i in q_tris[0])
        n = cockpit._norm(cockpit._cross(cockpit._sub(b, a), cockpit._sub(c, a)))
        pn = place.normal(n)
        idx = []
        for p, uv in zip(q.corners, q.uvs, strict=True):
            raw = cockpit._needle_vertex(place.point(p), uv, q.slot[0], pn, stride, q.slot[1])
            vi = seen.get(raw)
            if vi is None:
                vi = len(verts)
                seen[raw] = vi
                verts.append(raw)
            idx.append(vi)
        for i, j, k in q_tris:
            ai, bi, ci = idx[i], idx[j], idx[k]
            if len({ai, bi, ci}) < 3:
                continue
            tris.append((ai, bi, ci))
            if not q.single_sided:
                tris.append((ai, ci, bi))
    return verts, tris
