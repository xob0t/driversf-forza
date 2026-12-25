"""Attach native periodic FH4 dial faces to the winning conversion (#986).

Only the optional copy gets new resources. See research/fh4-dials.md.
"""

import copy
import struct
from dataclasses import dataclass

import numpy as np

from dsfforza.build import clone_vehicle, port_car, spool_limits
from dsfforza.convert import chassis_variants
from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.fh4_dials import welded_uv
from dsfforza.formats import dds, upvh
from dsfforza.formats import vehicle_mesh as vm
from dsfforza.formats.chnk import child, leaf_bytes

# MARH +16, in pass order. In the six diffuse passes per material,
# GPPM sampler 4256497666 wraps on both axes. The two depth passes
# have no diffuse read. See research/fh4-dials.md.
_PROGRAMS = {
    1: "136de898 0ca05817 93b45ec3 555b303b fbf4e15f 1084d289 2bd6d1fb abfce5f3",
    2: "0d112776 67b6a56a 93b45ec3 34bde47b b4023436 43e7c653 9c8f8d6d abfce5f3",
}


class _UnsupportedError(ValueError):
    """The baseline is valid but the optional split cannot be proved safe."""


def _drsp(vehc):
    return child(child(vehc, "MDXN"), "DRSP")


def _resources(stream, entries):
    resources = {}
    buffers = []
    for kind, vehc in enumerate(entries):
        drsp = _drsp(vehc)
        for _tag, i, field, uid in upvh.drsp_uids(stream, vehc):
            if field == "uid":
                if uid in resources:
                    raise _UnsupportedError("ambiguous resource owner")
                resources[uid] = (kind, drsp.children[i])
            elif field in ("vertex_buffer", "index_buffer"):
                buffers.append((kind, uid))
    if any(resources[uid][0] != kind for kind, uid in buffers):
        raise _UnsupportedError("shared geometry across entries")
    return resources


def _allocate(prefix, used):
    # Continue the winning Builder's 12-bit counters, including its VB and IB.
    last = max(u[2] * 16 + (u[0] >> 4) for u in used if u[3:7] == prefix)
    for i in range(last + 1, 4096):
        uid = clone_vehicle.vanilla_like_uid(prefix, i)
        if uid in used:
            raise _UnsupportedError("duplicate dial UID")
        used.add(uid)
        yield uid
    raise _UnsupportedError("no resource UIDs left")


def _donor(stream, resources, kind, material):
    owner, maco = resources[material]
    if maco.tag != "MACO":
        raise _UnsupportedError("wrong dial material type")
    info = dm.material_info(stream, maco)
    programs = [leaf_bytes(stream, child(m, "MARH"))[16:20].hex() for m in maco.children if m.tag == "MARC"]
    suffix = "_interior.matxml" if kind == 1 else "_chassis_lod1.matxml"
    if (
        owner not in ((1,) if kind == 1 else (1, 2))
        or not info["path"].lower().endswith(suffix)
        or programs != _PROGRAMS[kind].split()
        or {"ss_addressu", "ss_addressv"} & {p.lower() for p in info["params"]}
        or len(info["textures"]) != 1
    ):
        raise _UnsupportedError("unsupported dial material")
    (tid,) = info["textures"]
    # retarget_material rewrites matching type-9 slots in every pass.
    for marc in maco.children:
        if marc.tag == "MARC":
            for param in marc.children:
                if param.tag == "MARP":
                    data = leaf_bytes(stream, param)
                    if len(data) != 52 or (
                        struct.unpack_from("<I", data, 48)[0] == 9
                        and data[:32].split(b"\0", 1)[0] != b"g_texDiffuseMap"
                    ):
                        raise _UnsupportedError("unsupported dial binding")
    source, tex = resources[tid]
    if source != (1 if kind == 1 else 0) or tex.tag != "TEXC":
        raise _UnsupportedError("wrong dial texture owner")
    host = leaf_bytes(stream, child(tex, "DXTC"))
    fourcc = b"DXT1" if kind == 1 else b"DXT5"
    # DSF sRGB flag and the two verified host chains. Interior ends at
    # one BC block. Chassis_LOD1 uses four levels and alpha for specular.
    h, w = struct.unpack_from("<II", host, 12)
    levels = struct.unpack_from("<I", host, 28)[0]
    if (
        host[:4] != b"DDS "
        or host[84:88] != fourcc
        or not (host[108 + 1] & 0x80)
        or (w, h, levels) != (2048, 2048, 10 if kind == 1 else 4)
    ):
        raise _UnsupportedError("unsupported dial DDS")
    return owner, maco, source, tex, tid, host, fourcc, min(levels, 9)


@dataclass
class _Run:
    first: int
    stop: int
    headers: list[bytes]
    vertices: np.ndarray
    uv: np.ndarray


def _run(drsp, trace):
    """Reconcile the emitted corner sequence against the final index buffer."""
    if not trace or any(uv is None for _, _, uv in trace):
        raise _UnsupportedError("missing source or changed vertex pool")
    first = trace[0][0]
    stop = first
    for start, ids, uv in trace:
        if start != stop or ids.size != uv.size // 2:
            raise _UnsupportedError("noncontiguous dial")
        stop += ids.size
    (ib,) = (c for c in drsp.children if c.tag == "IXCK")
    hd = child(ib, "IXHD").payload or b""
    count, width = struct.unpack_from("<II", hd, 8)
    draws = spool_limits._draws(drsp, hd[:8], count)
    if not draws or width != 2 or first < 0 or first % 3 or stop <= first or stop > count or stop % 3:
        raise _UnsupportedError("unsupported draw layout")
    indices = np.frombuffer(child(ib, "IXDT").payload or b"", "<u2").astype(np.int64)
    if indices.size != count:
        raise _UnsupportedError("missing dial index data")
    if not np.array_equal(indices[first:stop], np.concatenate([ids for _, ids, _ in trace])):
        raise _UnsupportedError("index remap after emission")
    # A merged batch may itself have been split at DSF's primitive limit.
    # Only a unique, contiguous slice of one final draw is supported.
    (key,) = (k for k in draws if k[0] <= first and stop <= k[0] + k[1])
    # fill_entry duplicates part 0 for chassis variants. Only accept
    # byte-identical consumers (except UID), then verify the MODL parts.
    headers = [h.payload for h in draws[key]]
    if any(h[8:] != headers[0][8:] for h in headers):
        raise _UnsupportedError("shared dial range")
    _, _, vb, base = key
    result = welded_uv(indices[first:stop] + base, np.concatenate([uv for _, _, uv in trace]))
    if result is None:
        raise _UnsupportedError("conflicting dial weld")
    vertices, uv = result
    for start, length, buffer, offset in draws:
        if buffer == vb:
            for a, b in ((start, min(start + length, first)), (max(start, stop), start + length)):
                if a < b and np.isin(indices[a:b] + offset, vertices).any():
                    raise _UnsupportedError("shared dial vertex")
    return _Run(first, stop, headers, vertices, uv)


def _set_uv(stream, vx, run):
    _, count, stride = struct.unpack("<8sII", child(vx, "VXHD").payload or b"")
    raw = child(vx, "VXDT")
    elements = vm.parse_vdcl(leaf_bytes(stream, child(vx, "VDCL")))
    (elem,) = (e for e in elements if e.semantic == 8)
    if (
        elem.type != 8
        or elem.components < 2
        or elem.offset + 4 > stride
        or run.vertices.max() >= count
        or len(raw.payload or b"") != count * stride
    ):
        raise _UnsupportedError("unsupported dial UV layout")
    data = bytearray(raw.payload)
    vb = vm.VertexBuffer(run.headers[0][16:24], count, stride, elements, data)
    coords = vm.element_array(vb, elem)
    if len(np.unique(coords[run.vertices, :2], axis=0)) != 1:
        raise _UnsupportedError("already textured")
    coords[run.vertices, :2] = run.uv
    raw.payload = bytes(data)


def _split(stream, vehc, run, sb, new_mat, allocate, mask):
    """Split SBBH v4 in place. Retain the old UID on the first surviving slice."""
    h = child(sb, "SBBH").payload
    old = h[:8]
    first, count = struct.unpack_from("<II", h, 56)
    end = first + count
    slices = []
    if first < run.first:
        slices.append((old, h[8:16], first, run.first))
    slices.append((next(allocate), new_mat, run.first, run.stop))
    if run.stop < end:
        slices.append((next(allocate) if first < run.first else old, h[8:16], run.stop, end))
    if len(slices) == 1:
        raise _UnsupportedError("no baseline slice")
    split = []
    for uid, mat, a, b in slices:
        new = copy.deepcopy(sb)
        child(new, "SBBH").payload = uid + mat + h[16:56] + struct.pack("<II", a, b - a) + h[64:]
        split.append(new)
    drsp = _drsp(vehc)
    at = drsp.children.index(sb)
    drsp.children[at : at + 1] = split
    modl = child(child(vehc, "NONR"), "MODL")
    data = leaf_bytes(stream, modl)
    parts = chassis_variants._parts_lods(data)
    (target,) = ((p, m, u, f) for p, part in enumerate(parts) for m, u, f in part for uid in u if uid == old)
    part, m, uids, flags = target
    if m != mask:
        raise _UnsupportedError("unexpected dial LOD")
    i = uids.index(old)
    uids[i : i + 1] = [uid for uid, _, _, _ in slices]
    flags[i : i + 1] = [flags[i]] * len(slices)
    modl.payload = chassis_variants._write_modl(data, parts)
    return part, len(slices) - 1


def _links(stream, vehc, kind):
    # As in rebuild_drsp. MDID lists resources by type. VXDP appends
    # one zero stream selector per submodel after the list of UIDs.
    drsp = _drsp(vehc)
    headers = [leaf_bytes(stream, child(c, "SBBH")) for c in drsp.children if c.tag == "SBMC"]
    for c in drsp.children if kind else ():
        if c.tag == "VXCK":
            uid = leaf_bytes(stream, child(c, "VXHD"))[:8]
            users = [h[:8] for h in headers if h[16:24] == uid]
            child(c, "VXDP").payload = b"".join(users) + bytes(len(users))
        elif c.tag == "IXCK":
            uid = leaf_bytes(stream, child(c, "IXHD"))[:8]
            child(c, "IXDP").payload = b"".join(h[:8] for h in headers if h[48:56] == uid)
    ids = upvh.drsp_uids(stream, vehc)
    child(drsp, "MDID").payload = b"".join(
        uid
        for t in ("TEXC", "MACO", "SBMC", "VXCK", "IXCK")
        for tag, _, field, uid in ids
        if t == tag and field == "uid"
    )


def _attach(stream, entries, resources, used, kind, trace, rgba, variants):
    run = _run(_drsp(entries[kind]), trace)
    h = run.headers[0]
    uid, material, vb = h[:8], h[8:16], h[16:24]
    owner, mac, source, tex, old, host, fourcc, levels = _donor(stream, resources, kind, material)
    if resources[vb][0] != kind or any(resources[header[:8]][0] != kind for header in run.headers):
        raise _UnsupportedError("wrong geometry owner")
    _set_uv(stream, resources[vb][1], run)
    allocate = _allocate(uid[3:7], used)
    tu, mu = next(allocate), next(allocate)
    raw = dds.dds_file(rgba, 1024, 1024, levels, host, fourcc)
    texture = dm.texture_entry(tex, raw, tu)
    mat = dm.retarget_material(stream, mac, {old: tu}, mu)
    for index, item in ((source, texture), (owner, mat)):
        children = _drsp(entries[index]).children
        children.insert(next(i for i, e in enumerate(children) if e.tag == "SBMC"), item)
    parts = {}
    for header in run.headers:
        sb = resources[header[:8]][1]
        part, extra = _split(stream, entries[kind], run, sb, mu, allocate, 64 if kind == 1 else 2)
        parts[part] = extra
    if len(parts) != len(run.headers) or set(parts) != {0, *variants.get("parts", [])}:
        raise _UnsupportedError("unexpected dial consumers")
    return {"triangles": (run.stop - run.first) // 3, "material": mu.hex(), "texture": tu.hex(), "extra": extra}


def install(stream, clones, report, face, folder, limits, read_limit):
    """Try both views on a disposable copy only after the baseline won all retries."""
    cockpit = (report.get("cockpit") or {}).get("interior") or {}
    exterior = report.get("exterior") or {}
    variants = report.get("chassis_variants", {})
    traces = [cockpit.pop("_dial", None), exterior.pop("_dial", None)]
    if not all(traces):
        report["printed_gauge"] = {"skipped": "missing source trace"}
        return clones
    trial = copy.deepcopy(clones)
    try:
        resources = _resources(stream, trial)
        used = set(resources) | {uid for e in trial for uid in clone_vehicle.part_uids(stream, e)}
        rgba = dm.Texturing(folder)._convert_texels_batch(fm.INTERIOR, np.asarray(face.image))
        added = [
            _attach(stream, trial, resources, used, k, t, rgba, variants.get(str(k), {}))
            for k, t in enumerate(traces, 1)
        ]
        for k, e in enumerate(trial):
            _links(stream, e, k)
        sizes = {}
        for k, e in enumerate(trial):
            sizes[str(k)], errors = port_car.check_entry(e, k, *limits, read_limit)
            if errors:
                raise _UnsupportedError(", ".join(errors))
    except (ValueError, KeyError, IndexError, StopIteration, struct.error) as exc:
        report["printed_gauge"] = {"skipped": str(exc)}
        return clones
    report["sizes"] = sizes
    for k, (view, change) in enumerate(zip((cockpit, exterior), added, strict=True), 1):
        if v := variants.get(str(k)):
            v["submodels"] += len(v["parts"]) * change["extra"]
        view["submodels"] += change["extra"]
        view["printed_gauge"] = change
    return trial
