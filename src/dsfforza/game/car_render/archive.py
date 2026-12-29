"""Shallow archive parsing, shared textures and vertex data decoding."""

from __future__ import annotations

import math
import threading
from pathlib import Path

import numpy as np

from dsfforza.formats.vehicle_mesh import child, payload

_SHARED: dict = {}
SHARED_KEEP = 2  # archives whose shared materials stay read (render_compare diff reads two)
_CACHE_LOCK = threading.Lock()


def _decode_texture(stream, texc) -> np.ndarray:
    from dsfforza.formats.dds import decode_dds

    w, h, px = decode_dds(payload(stream, child(texc, "DXTC")))
    # Keep as uint8 (4x smaller than eager float32) without copying `px`; `_sample` / `_sample_clamp`
    # expand only the sampled texels to float32 / 255 on demand.
    return np.frombuffer(px, np.uint8).reshape(h, w, 4)


_SHALLOW_INDEX: dict[tuple[str, int, int], tuple[list, dict[int, int]]] = {}


def _parse_drsp_shallow(stream, mdxn, *, need_mesh: bool = True):
    """Parse MDXN -> DRSP(s) -> direct children, leaving MACO's MARC/MARP trees unparsed
    until a material UID is actually used by a rendered submodel."""
    from dsfforza.formats.chnk import parse_entry

    if mdxn.children is None:
        mdxn = parse_entry(stream, mdxn, depth=1)
    mesh_tags = ("VXCK", "IXCK", "SBMC") if need_mesh else ()
    for drsp in mdxn.children:
        if drsp.tag != "DRSP":
            continue
        if drsp.children is None:
            drsp.children = parse_entry(stream, drsp, depth=0).children
        new_kids = []
        for c in drsp.children:
            if c.children is None and c.tag in ("TEXC", "MACO", *mesh_tags):
                c = parse_entry(stream, c, depth=0)
            new_kids.append(c)
        drsp.children = new_kids
    return mdxn


def _parse_vehc_shallow(stream, orig, *, need_mesh: bool = True):
    """Parse a VEHC's NONR fully and its MDXN/DRSP shallowly (no MACO MARC/MARP recursion)."""
    from dsfforza.formats.chnk import parse_entry

    vehc = parse_entry(stream, orig, depth=0)
    new_kids = []
    for c in vehc.children:
        if c.tag == "NONR":
            new_kids.append(parse_entry(stream, c))
        elif c.tag == "MDXN":
            new_kids.append(_parse_drsp_shallow(stream, c, need_mesh=need_mesh))
        else:
            new_kids.append(c)
    vehc.children = new_kids
    return vehc


def _shallow_archive(archive: Path, stream) -> tuple[list, dict[int, int]]:
    """Parse only the root entry table (depth=0) and SSIC (with MACO MARC/MARP trees left
    unparsed) once per archive file version, returning (root_entries, {spool_id: root_index})."""
    from dsfforza.formats.chnk import parse_entry, read_chunk
    from dsfforza.formats.vehicles import parse_sslp

    st = archive.stat()
    key = (str(archive.resolve()), st.st_size, st.st_mtime_ns)
    with _CACHE_LOCK:
        hit = _SHALLOW_INDEX.get(key)
        if hit is not None:
            return hit
        while len(_SHALLOW_INDEX) >= SHARED_KEEP:
            del _SHALLOW_INDEX[next(iter(_SHALLOW_INDEX))]
        root_entries = read_chunk(stream, 0, depth=0).entries
        ssic_idx = next(i for i, e in enumerate(root_entries) if e.tag == "SSIC")
        ssic = parse_entry(stream, root_entries[ssic_idx], depth=0)
        ssic.children = [
            parse_entry(stream, c)
            if c.tag == "NONR"
            else (_parse_drsp_shallow(stream, c, need_mesh=False) if c.tag == "MDXN" else c)
            for c in ssic.children
        ]
        root_entries[ssic_idx] = ssic
        sslp = parse_sslp(payload(stream, child(child(ssic, "NONR"), "SSLP")))
        by_id = {sid: idx for sid, idx, _ in sslp}
        hit = (root_entries, by_id)
        _SHALLOW_INDEX[key] = hit
        return hit


def _shared(archive: Path, stream, entries) -> tuple[dict, dict, dict, dict]:
    """The archive's shared SSIC materials and textures (uid -> MACO entry / parsed info /
    TEXC entry / decoded texture), indexed once per archive file version without parsing
    unused MACO MARC/MARP trees."""
    from dsfforza.formats.chnk import walk

    st = archive.stat()
    key = (str(archive.resolve()), st.st_size, st.st_mtime_ns)
    with _CACHE_LOCK:
        if key not in _SHARED:
            while len(_SHARED) >= SHARED_KEEP:
                del _SHARED[next(iter(_SHARED))]
            maco_entries, textures = {}, {}
            ssic = next(e for e in entries if e.tag == "SSIC")
            for _, e in walk(ssic.children):
                if e.tag == "TEXC":
                    textures[payload(stream, child(e, "UIDC"))[:8]] = e
                elif e.tag == "MACO":
                    maco_entries[payload(stream, child(e, "MAHE"))[:8]] = e
            _SHARED[key] = (maco_entries, {}, textures, {})
        return _SHARED[key]


def _decode_normals(packed: np.ndarray) -> np.ndarray:
    polar = (packed[:, 0] - 128) / 127 * math.pi
    azimuth = (packed[:, 1] - 128) / 128 * math.pi
    return np.stack((np.sin(polar) * np.sin(azimuth), np.cos(polar), np.sin(polar) * np.cos(azimuth)), axis=1).astype(
        np.float32
    )


def _quat_matrix(q) -> np.ndarray:
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float32,
    )


def _vb_semantic(vb, cache: dict, semantic: int) -> np.ndarray | None:
    """Decode one vertex buffer semantic on demand into float32, cached per VB."""
    from dsfforza.formats import vehicle_mesh as vm

    entry = cache.get(vb.uid)
    if entry is None:
        raw = np.frombuffer(vb.data, np.uint8)[: vb.count * vb.stride].reshape(vb.count, vb.stride)
        by_sem = {}
        for e in vb.elements:
            by_sem.setdefault(e.semantic, e)
        entry = {"raw": raw, "elems": by_sem, "dec": {}}
        cache[vb.uid] = entry
    dec = entry["dec"]
    if semantic in dec:
        return dec[semantic]
    e = entry["elems"].get(semantic)
    if e is None:
        dec[semantic] = None
        return None
    fmt, size = vm.COMPONENT_TYPES[e.type]
    dtype = {"h": "<i2", "B": "u1", "e": "<f2"}[fmt]
    block = np.ascontiguousarray(entry["raw"][:, e.offset : e.offset + e.components * size])
    arr = block.view(dtype).reshape(vb.count, e.components).astype(np.float32)
    dec[semantic] = arr
    return arr


def _vb_pos_ao(vb, cache: dict, upright_offsets=None) -> tuple[np.ndarray, np.ndarray | None]:
    """Per-vertex scaled positions (V, 3) and optional AO (V,), cached per mesh and pose."""
    from dsfforza.formats import vehicle_mesh as vm

    p = _vb_semantic(vb, cache, 0)
    dec = cache[vb.uid]["dec"]
    # A wheel draw must still see local positions if it shares this VB.
    key = "_body_pos_ao" if upright_offsets else "_pos_ao"
    res = dec.get(key)
    if res is None:
        pos_v = p[:, :3] / 4096
        # Upright draws can also be listed in part 0. Bind each vertex
        # before gathering indices, independent of which part draws it first.
        panel = cache[vb.uid]["elems"].get(9)
        # Same four-byte VDCL layouts as forza2dsf.hubs._buffers.
        if upright_offsets and vb.count and panel and panel.components == 4 and panel.type in (2, 6):
            s9 = vm.element_array(vb, panel)
            for (slot, model), dy in upright_offsets.items():
                match = (s9[:, 0] == slot) & (s9[:, 1] == model)
                pos_v[match, 1] += dy
        ao_v = p[:, 3] / 4096 if p.shape[1] > 3 else None
        res = (pos_v, ao_v)
        dec[key] = res
    return res


def _vb_normals(vb, cache: dict) -> np.ndarray | None:
    """Per-vertex decoded normals (V, 3) float32, computed once per VB."""
    s5 = _vb_semantic(vb, cache, 5)
    if s5 is None:
        return None
    dec = cache[vb.uid]["dec"]
    nrm_v = dec.get("_nrm")
    if nrm_v is None:
        nrm_v = _decode_normals(s5)
        dec["_nrm"] = nrm_v
    return nrm_v


def _submodel_triangles(
    mesh, sub, cache: dict, *, fibre=None, tangent=None, positions_only: bool = False, upright_offsets=None
):
    """(pos, nrm, uv, ao) per triangle corner of one submodel: (n, 3, ...)."""
    vb = mesh.vertex_buffers[sub.vertex_buffer]
    idx = np.frombuffer(mesh.index_buffers[sub.index_buffer], "<u2")[
        sub.first_index : sub.first_index + sub.index_count
    ].astype(np.int64)
    idx = idx[: len(idx) // 3 * 3] + sub.base_vertex
    idx = idx[(idx < vb.count).reshape(-1, 3).all(axis=1).repeat(3)]
    pos_v, ao_v = _vb_pos_ao(vb, cache, upright_offsets)
    pos = pos_v[idx].reshape(-1, 3, 3)
    if positions_only:
        return pos, None, None, None
    ao = (ao_v[idx] if ao_v is not None else np.full(len(idx), 0.5, np.float32)).reshape(-1, 3)
    nrm_v = _vb_normals(vb, cache)
    nrm = nrm_v[idx].reshape(-1, 3, 3) if nrm_v is not None else None
    s8 = _vb_semantic(vb, cache, 8)
    uv = s8[idx, :2].reshape(-1, 3, 2) if s8 is not None else np.zeros((len(idx) // 3, 3, 2), np.float32)
    if fibre is not None:
        # s12.w carries the angle about the panel normal in its spherical basis.
        s5 = _vb_semantic(vb, cache, 5)
        s12 = _vb_semantic(vb, cache, 12)
        phi = (s5[idx, 1] - 128) / 128 * math.pi
        a = s12[idx, 3:4]
        axis = np.column_stack((np.cos(phi), np.zeros_like(phi), -np.sin(phi)))
        polar = np.cross(axis, nrm.reshape(-1, 3))
        fibre.append((polar * np.cos(a) + axis * np.sin(a)).reshape(-1, 3, 3))
    if tangent is not None:
        # s12.xyzw carries the DSF-space unit tangent (T.xyz) and handedness (+/-1).
        s12 = _vb_semantic(vb, cache, 12)
        if s12 is not None and s12.shape[1] >= 4:
            tangent.append(s12[idx, :4].reshape(-1, 3, 4))
        else:
            tangent.append(np.zeros((len(idx) // 3, 3, 4), np.float32))
    return pos, nrm, uv, ao


def _fades_in(mesh, sub, cache: dict) -> bool:
    """Whether every vertex a submodel draws has vertex semantic 9 byte 3 = 2: the wheel's
    speed-blur disc (GLOBAL_Wheel_Blur_SpokeDisc and the ports' copies of it), whose
    programs fade it in with the wheel's speed (opacity 2.5 b - 0.15; SSIC GPCH 21 to 40),
    so it is invisible at rest (issue #221). Byte 3 = 1 is always drawn, 0 fades out."""
    vb = mesh.vertex_buffers[sub.vertex_buffer]
    s9 = _vb_semantic(vb, cache, 9)
    if s9 is None or s9.shape[1] < 4:
        return False
    idx = np.frombuffer(mesh.index_buffers[sub.index_buffer], "<u2")[
        sub.first_index : sub.first_index + sub.index_count
    ].astype(np.int64)
    idx = idx + sub.base_vertex
    idx = idx[idx < vb.count]
    return bool(len(idx)) and bool((s9[idx, 3] == 2).all())


def _face_normals(pos: np.ndarray) -> np.ndarray:
    n = np.cross(pos[:, 1] - pos[:, 0], pos[:, 2] - pos[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    return np.repeat(n[:, None], 3, axis=1).astype(np.float32)


def _parse_vehc_nonr(stream, orig):
    """Parse a VEHC's top-level children and its NONR subtree, leaving MDXN unparsed."""
    from dsfforza.formats.chnk import parse_entry

    vehc = parse_entry(stream, orig, depth=0)
    vehc.children = [parse_entry(stream, c) if c.tag == "NONR" else c for c in vehc.children]
    return vehc


def _submodel_s9(mesh, sub, cache: dict) -> np.ndarray | None:
    """Vertex semantic 9 per triangle corner of one submodel (n, 3, 4), in
    _submodel_triangles' order; None without it."""
    vb = mesh.vertex_buffers[sub.vertex_buffer]
    s9 = _vb_semantic(vb, cache, 9)
    if s9 is None:
        return None
    idx = np.frombuffer(mesh.index_buffers[sub.index_buffer], "<u2")[
        sub.first_index : sub.first_index + sub.index_count
    ].astype(np.int64)
    idx = idx[: len(idx) // 3 * 3] + sub.base_vertex
    idx = idx[(idx < vb.count).reshape(-1, 3).all(axis=1).repeat(3)]
    return s9[idx].reshape(-1, 3, s9.shape[1])


def _ensure_maco_parsed(stream, maco):
    from dsfforza.formats.chnk import parse_entry

    if maco.children is None or any(c.tag == "MARC" and c.children is None for c in maco.children):
        return parse_entry(stream, maco)
    return maco
