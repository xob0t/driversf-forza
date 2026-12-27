"""Rebuilding an entry: DRSP and MODL from the Builder, MODL parts, the host's wheels and
hubs, wheel collision and settling."""

from __future__ import annotations

import copy
import math
import struct
from collections import Counter
from dataclasses import dataclass, field

from dsfforza.convert.forza2dsf.builder import Builder, NewSub
from dsfforza.formats.chnk import Entry, child, leaf_bytes
from dsfforza.formats.vehicle_mesh import payload


def lights_template(stream, full: Entry):
    """(Lights MACO, its texture UID) of the full entry, the template of the interior
    entry's gloss materials (cockpit.convert_interior; most host interiors have no Lights
    MACO of their own); None without one."""
    from dsfforza.convert import dsf_materials

    found = dsf_materials.host_materials(stream, child(child(full, "MDXN"), "DRSP")).get(dsf_materials.LIGHTS_MAT)
    if found is None or not found[1]["textures"]:
        return None
    return found[0], next(iter(found[1]["textures"]))


def entry_like(template: Entry, payload_bytes: bytes | None = None, children: list[Entry] | None = None) -> Entry:
    e = copy.deepcopy(template)
    e.payload = payload_bytes
    if children is not None:
        e.children = children
    return e


class _TwinMap(dict[bytes, NewSub]):
    """`{source_sub_uid: twin_NewSub}` returned by `rebuild_drsp`, carrying the
    in-memory DRSP state needed by `rebuild_modl` to merge identical shared
    `FORZA_LensMultiply` transparent submodels on each `(part, mask)`."""

    def __init__(self, pairs: dict[bytes, NewSub], builder: Builder, shared_mul_mats: frozenset[bytes], sync_drsp):
        super().__init__(pairs)
        self.builder = builder
        self.shared_mul_mats = shared_mul_mats
        self.sync_drsp = sync_drsp


def _mul_material_uids(stream, tex_mat: list[Entry]) -> set[bytes]:
    """Material UIDs of `FORZA_LensMultiply_*` MACOs present in `tex_mat`."""
    from dsfforza.convert.lamp_shaders import MAT_PREFIX_MUL

    out: set[bytes] = set()
    for e in tex_mat:
        if e.tag != "MACO":
            continue
        matx = leaf_bytes(stream, child(e, "MATX")).split(b"\0", 1)[0].decode("latin-1", "replace")
        if matx.rsplit("\\", 1)[-1].startswith(MAT_PREFIX_MUL):
            out.add(leaf_bytes(stream, child(e, "MAHE"))[:8])
    return out


def _pack_sbmc(sbmc_t: Entry, sub: NewSub, vb_uid: dict[int, bytes], ib_uid: bytes) -> Entry:
    sbbh = struct.pack(
        "<8s8s8s8sI12s8sII8s",
        sub.uid,
        sub.material,
        vb_uid[sub.stride],
        bytes(8),
        sub.base_vertex,
        bytes(12),
        ib_uid,
        sub.first_index,
        sub.index_count,
        bytes(8),
    )
    return entry_like(sbmc_t, children=[entry_like(sbmc_t.children[0], sbbh)])


def _build_twin_map(
    stream,
    drsp: Entry,
    builder: Builder,
    sub_twins: dict[bytes, NewSub],
    mul_to_refl: dict[bytes, bytes],
    tex_mat: list[Entry],
    sbmc_t: Entry,
    vxck_by_stride: dict[int, Entry],
    ixck_entry: Entry,
    mdid_entry: Entry,
    template_ixhd: bytes,
    vb_uid: dict[int, bytes],
    ib_uid: bytes,
    texture_uids: list[bytes],
    material_uids: list[bytes],
) -> dict[bytes, NewSub]:
    """Wrap `sub_twins` in `_TwinMap` when emitting lenses share a `FORZA_LensMultiply` MACO."""
    mul_mats = _mul_material_uids(stream, tex_mat)
    shared_mul_mats = frozenset(v for v in mul_to_refl.values() if v in mul_mats)
    if not shared_mul_mats:
        return sub_twins

    def _sync_drsp() -> None:
        cur_sbmcs = [_pack_sbmc(sbmc_t, sub, vb_uid, ib_uid) for sub in builder.subs]
        for st, vxck in vxck_by_stride.items():
            users = [s.uid for s in builder.subs if s.stride == st]
            child(vxck, "VXDP").payload = b"".join(users) + bytes(len(users))
        child(ixck_entry, "IXHD").payload = ib_uid + struct.pack("<II", len(builder.indices), 2) + template_ixhd[16:]
        child(ixck_entry, "IXDP").payload = b"".join(s.uid for s in builder.subs)
        child(ixck_entry, "IXDT").payload = struct.pack(f"<{len(builder.indices)}H", *builder.indices)
        cur_mdid = (
            texture_uids
            + material_uids
            + [s.uid for s in builder.subs]
            + [vb_uid[s] for s in builder.buffers]
            + [ib_uid]
        )
        mdid_entry.payload = b"".join(cur_mdid)
        drsp.children = [*tex_mat, *cur_sbmcs, *vxck_by_stride.values(), ixck_entry, mdid_entry]

    return _TwinMap(sub_twins, builder, shared_mul_mats, _sync_drsp)


def _expand_builder_twins(builder: Builder, mul_to_refl: dict[bytes, bytes] | None) -> dict[bytes, NewSub]:
    """Create twin submodels for `mul_to_refl` entries sharing the exact same VB/IB slice."""
    sub_twins: dict[bytes, NewSub] = {}
    if not mul_to_refl:
        return sub_twins
    twins: list[NewSub] = []
    for sub in list(builder.subs):
        refl_mat = mul_to_refl.get(sub.material)
        if refl_mat is not None:
            twin = NewSub(
                uid=builder.new_uid(),
                material=refl_mat,
                stride=sub.stride,
                base_vertex=sub.base_vertex,
                first_index=sub.first_index,
                index_count=sub.index_count,
                flag=7,
            )
            twins.append(twin)
            sub_twins[sub.uid] = twin
    if twins:
        builder.subs.extend(twins)
    return sub_twins


def rebuild_drsp(
    stream,
    drsp: Entry,
    builder: Builder,
    keep_host_materials: bool,
    templates: dict | None = None,
    *,
    mul_to_refl: dict[bytes, bytes] | None = None,
) -> dict[bytes, NewSub]:
    """Replace SBMC/VXCK/IXCK/MDID in a DRSP with the builder's contents. The
    host's own textures and materials are dropped unless keep_host_materials.
    `templates` (stride -> VXCK) sets the vertex declaration of that stride's
    buffer whatever the host has.
    `mul_to_refl` (mul material UID -> refl material UID, or emitting refl UID ->
    shared mul UID): creates twin submodels sharing the exact same VB/IB slice
    (zero extra vertex/index bytes), returning {source_sub_uid: twin_NewSub}."""
    sub_twins = _expand_builder_twins(builder, mul_to_refl)
    old = drsp.children
    keep_tags = {"TEXC", "MACO"} if keep_host_materials else set()
    tex_mat = [e for e in old if e.tag in keep_tags]
    sbmc_t = next(e for e in old if e.tag == "SBMC")
    vxck_t, buffers = {}, {}
    for n, e in enumerate(old):
        if e.tag == "VXCK":
            hd = payload(stream, child(e, "VXHD"))
            stride = struct.unpack_from("<I", hd, 12)[0]
            vxck_t[stride] = e
            buffers[hd[:8]] = (stride, n)
    # A buffer takes its vertex declaration from the host buffer its materials are
    # drawn from, where the host has one of that stride; else from the host's last
    # buffer of the stride. Hosts 119, 146 and 208 keep a second stride-20 layout
    # after the needles' in the interior: the needles got it, its semantic 8 has no
    # gauge id (DashboardInstrument), and they would never turn.
    own = {}  # (material, stride) -> index in `old` of the host buffer it is drawn from
    for e in old:
        if e.tag == "SBMC":
            d = payload(stream, child(e, "SBBH"))
            if d[16:24] in buffers:
                own.setdefault((d[8:16], buffers[d[16:24]][0]), buffers[d[16:24]][1])
    template = {}
    for stride in builder.buffers:
        mine = [own[s.material, stride] for s in builder.subs if s.stride == stride and (s.material, stride) in own]
        if stride in (templates or {}):  # a layout the caller needs (digital dials: the Volt's)
            template[stride] = templates[stride]
        else:
            template[stride] = old[max(mine, key=mine.count)] if mine else vxck_t[stride]
    ixck_t = next(e for e in old if e.tag == "IXCK")
    mdid_t = next(e for e in old if e.tag == "MDID")

    vb_uid = {stride: builder.new_uid() for stride in builder.buffers}
    ib_uid = builder.new_uid()

    sbmcs = [_pack_sbmc(sbmc_t, sub, vb_uid, ib_uid) for sub in builder.subs]
    vxck_by_stride: dict[int, Entry] = {}
    for stride, data in builder.buffers.items():
        t = template[stride]
        users = [s.uid for s in builder.subs if s.stride == stride]
        hd = vb_uid[stride] + struct.pack("<II", len(data) // stride, stride)
        dp = b"".join(users) + bytes(len(users))
        kids = []
        for c in t.children:
            body = {"VXHD": hd, "VXDP": dp, "VXDT": bytes(data)}.get(c.tag)
            kids.append(entry_like(c, body if body is not None else payload(stream, c)))
        vxck_by_stride[stride] = entry_like(t, children=kids)
    template_ixhd = payload(stream, child(ixck_t, "IXHD"))
    ixhd = ib_uid + struct.pack("<II", len(builder.indices), 2) + template_ixhd[16:]
    ixdp = b"".join(s.uid for s in builder.subs)
    ixdt = struct.pack(f"<{len(builder.indices)}H", *builder.indices)
    kids = [entry_like(c, {"IXHD": ixhd, "IXDP": ixdp, "IXDT": ixdt}[c.tag]) for c in ixck_t.children]
    ixck_entry = entry_like(ixck_t, children=kids)

    texture_uids = [leaf_bytes(stream, child(e, "UIDC"))[:8] for e in tex_mat if e.tag == "TEXC"]
    material_uids = [leaf_bytes(stream, child(e, "MAHE"))[:8] for e in tex_mat if e.tag == "MACO"]
    mdid_uids = (
        texture_uids + material_uids + [s.uid for s in builder.subs] + [vb_uid[s] for s in builder.buffers] + [ib_uid]
    )
    mdid_entry = entry_like(mdid_t, b"".join(mdid_uids))
    drsp.children = [*tex_mat, *sbmcs, *vxck_by_stride.values(), ixck_entry, mdid_entry]

    if not (mul_to_refl and sub_twins):
        return sub_twins
    return _build_twin_map(
        stream,
        drsp,
        builder,
        sub_twins,
        mul_to_refl,
        tex_mat,
        sbmc_t,
        vxck_by_stride,
        ixck_entry,
        mdid_entry,
        template_ixhd,
        vb_uid,
        ib_uid,
        texture_uids,
        material_uids,
    )


# Engine transparent submodel limit per MODL LOD (Driver.exe 0x006C1EC0; forza-lenses-re.md section 8).
MAX_TRANSPARENT_SUBS = 15
_MAX_DRAW_INDICES = 3 * 0xFFFF


def _pack_mul_groups(spans: list[tuple[NewSub, int, int]]) -> list[tuple[int, list[NewSub]]]:
    """Group `(sub, lo_vertex, hi_vertex)` spans within DSF's 16-bit vertex and primitive limits."""
    all_lo = min(lo for _, lo, _ in spans)
    all_hi = max(hi for _, _, hi in spans)
    if all_hi - all_lo <= 0xFFFF and sum(s.index_count for s, _, _ in spans) <= _MAX_DRAW_INDICES:
        return [(all_lo, [s for s, _, _ in spans])]
    groups: list[tuple[int, list[NewSub]]] = []
    cur: list[NewSub] = []
    lo = hi = count = 0
    for s, s_lo, s_hi in sorted(spans, key=lambda item: (item[1], item[2])):
        if cur and (max(hi, s_hi) - min(lo, s_lo) > 0xFFFF or count + s.index_count > _MAX_DRAW_INDICES):
            groups.append((lo, cur))
            cur = []
        if not cur:
            lo, hi, count = s_lo, s_hi, s.index_count
        else:
            lo, hi, count = min(lo, s_lo), max(hi, s_hi), count + s.index_count
        cur.append(s)
    if cur:
        groups.append((lo, cur))
    return groups


def _merge_mul_group(builder: Builder, subs: list[NewSub], replaced: set[bytes]) -> list[NewSub]:
    """Merge identical-material `FORZA_LensMultiply` submodels into minimal draw calls."""
    spans: list[tuple[NewSub, int, int]] = []
    empties: list[NewSub] = []
    b_idx = builder.indices
    for s in subs:
        if s.index_count <= 0:
            empties.append(s)
            continue
        sl = b_idx[s.first_index : s.first_index + s.index_count]
        spans.append((s, s.base_vertex + min(sl), s.base_vertex + max(sl)))
    if len(spans) <= 1:
        return subs
    out: list[NewSub] = list(empties)
    for base, grp in _pack_mul_groups(spans):
        if len(grp) == 1:
            out.append(grp[0])
            continue
        first = len(b_idx)
        for s in grp:
            delta = s.base_vertex - base
            sl = b_idx[s.first_index : s.first_index + s.index_count]
            b_idx.extend(sl if delta == 0 else [i + delta for i in sl])
        merged = NewSub(
            builder.new_uid(),
            grp[0].material,
            grp[0].stride,
            base,
            first,
            len(b_idx) - first,
            grp[0].flag,
        )
        builder.subs.append(merged)
        replaced.update(s.uid for s in grp)
        out.append(merged)
    return out


def _merge_lod_muls(expanded: list[NewSub], twin_map: _TwinMap, replaced: set[bytes]) -> list[NewSub]:
    """Collapse multiple shared `FORZA_LensMultiply` submodels in one `(part, mask)` LOD."""
    by_key: dict[tuple[bytes, int, int], list[NewSub]] = {}
    for s in expanded:
        if s.material in twin_map.shared_mul_mats:
            by_key.setdefault((s.material, s.stride, s.flag), []).append(s)
    merges = {k: _merge_mul_group(twin_map.builder, grp, replaced) for k, grp in by_key.items() if len(grp) > 1}
    if not merges:
        return expanded
    out: list[NewSub] = []
    emitted: set[tuple[bytes, int, int]] = set()
    for s in expanded:
        key = (s.material, s.stride, s.flag)
        if key in merges:
            if key not in emitted:
                out.extend(merges[key])
                emitted.add(key)
        else:
            out.append(s)
    return out


def rebuild_modl(
    template: bytes,
    part_lods: dict[int, dict[int, list[NewSub]]],
    *,
    sub_twins: dict[bytes, NewSub] | None = None,
    optics_order: dict[bytes, int] | None = None,
    transparent_first: bool = False,
) -> bytes:
    """Keep the part records; rewrite the LOD tables. part_lods maps part index
    -> {mask: submodels}. Other LOD entries are emptied.

    When `sub_twins` or `optics_order` is given, twin FORZA_LensReflect/Multiply
    submodels are expanded alongside their sources, identical shared
    FORZA_LensMultiply submodels on the same `(part, mask)` are merged, and all
    transparent submodels (flag == 7) are ordered strictly at 0..T-1 (mul -> refl
    -> cover -> GLOBAL_Glass) before opaque submodels, asserting T < 16 per LOD."""
    part_count, _lod_count, lod_offset, _ = struct.unpack_from("<4I", template)
    out = bytearray(template[:lod_offset])
    lods = []  # (mask, [(uid, flag)])
    sort_transparent = transparent_first or bool(sub_twins or optics_order)
    order_map = optics_order or {}
    twin_map = sub_twins if isinstance(sub_twins, _TwinMap) else None
    replaced_muls: set[bytes] = set()

    def _sub_key(s: NewSub) -> int:
        o = order_map.get(s.material)
        if o is not None:
            return o
        return 4 if s.flag == 7 else 5

    for p in range(part_count):
        r = 0x10 + p * 0x60
        count, offset = struct.unpack_from("<II", template, r + 0x48)
        host_masks = list(dict.fromkeys(struct.unpack_from("<I", template, offset + k * 16)[0] for k in range(count)))
        wanted: dict[int, list[tuple[bytes, int]]] = {}
        for mask, subs in part_lods.get(p, {}).items():
            if sort_transparent:
                expanded: list[NewSub] = []
                for s in subs:
                    expanded.append(s)
                    if sub_twins:
                        tw = sub_twins.get(s.uid)
                        if tw is not None:
                            expanded.append(tw)
                if twin_map is not None:
                    expanded = _merge_lod_muls(expanded, twin_map, replaced_muls)
                expanded.sort(key=_sub_key)
                n_trans = sum(1 for s in expanded if s.flag == 7)
                if n_trans > MAX_TRANSPARENT_SUBS:
                    raise ValueError(
                        f"MODL part {p} mask {mask} has {n_trans} transparent submodels "
                        f"(limit {MAX_TRANSPARENT_SUBS}, engine requires T < 16)"
                    )
                wanted[mask] = [(s.uid, s.flag) for s in expanded]
            else:
                wanted[mask] = [(s.uid, s.flag) for s in subs]
        masks = host_masks + [m for m in wanted if m not in host_masks]
        struct.pack_into("<II", out, r + 0x48, len(masks), lod_offset + len(lods) * 16)
        for mask in masks:
            lods.append((mask, wanted.get(mask, [])))
    if twin_map is not None and replaced_muls:
        referenced = {uid for _, subs in lods for uid, _ in subs}
        twin_map.builder.subs = [s for s in twin_map.builder.subs if s.uid not in replaced_muls or s.uid in referenced]
        twin_map.sync_drsp()
    struct.pack_into("<I", out, 4, len(lods))
    uid_list = lod_offset + len(lods) * 16
    extra_list = uid_list + sum(len(s) for _, s in lods) * 8
    uid_bytes, extra_bytes, entries = bytearray(), bytearray(), bytearray()
    for mask, subs in lods:
        entries += struct.pack("<4I", mask, len(subs), uid_list + len(uid_bytes), extra_list + len(extra_bytes))
        for uid, flag in subs:
            uid_bytes += uid
            extra_bytes += struct.pack("<I", flag)
    return bytes(out) + bytes(entries) + bytes(uid_bytes) + bytes(extra_bytes)


@dataclass
class HostWheels:
    """The host's wheels, read from its own hierarchy (research/hosts.md). Hub
    height and axle midpoint differ per host (Desanne y -0.398, z 0.1155; 370Z
    -0.326; Skyline R33 and F-150 y 0), and 33 four-wheeled vanilla cars keep the front and
    rear wheels in two MODL parts."""

    hubs: list[tuple[float, float, float]]  # UPVH wheel table, in table order
    hub_y: float
    axle_mid: float
    full_parts: list[int]  # full-entry MODL parts the wheel records point at
    exterior_parts: list[int]  # exterior MODL parts the wheel records' LOD links point at
    axles: dict = field(default_factory=dict)  # (kind, part) -> "front", "rear" or "both"


def host_wheels(
    upvh_data: bytes, full_modl: bytes, exterior_modl: bytes | None = None, *, wheel_count: int = 4
) -> HostWheels:
    from dsfforza.formats import upvh as upvh_mod

    h = upvh_mod.parse(upvh_data)
    hubs = [w[:3] for w in h.vec4s("wheels")]
    if len(hubs) != wheel_count:
        raise ValueError(f"host has {len(hubs)} wheels; the converter needs {wheel_count}")
    zs = [w[2] for w in hubs]
    full_ids = upvh_mod.modl_part_uids(full_modl)
    wheels = [r for r in h.records if r.type == 2]
    full_parts = sorted({full_ids.index(r.uid) for r in wheels if r.uid in full_ids})
    ext_parts: list[int] = []
    if exterior_modl is not None:
        ext_ids = upvh_mod.modl_part_uids(exterior_modl)
        links = h.lod_links()
        ext_parts = sorted(
            {
                ext_ids.index(links[r.lod_link][1])
                for r in wheels
                if 0 <= r.lod_link < len(links) and links[r.lod_link][1] in ext_ids
            }
        )
    if not full_parts:
        raise ValueError("no MODL part for the host's wheel records")
    mid = sum(zs) / len(zs)
    seen: dict = {}
    for r in wheels:
        if not 0 <= r.wheel < len(hubs):
            continue
        axle = "front" if hubs[r.wheel][2] > mid else "rear"
        if r.uid in full_ids:
            seen.setdefault((0, full_ids.index(r.uid)), set()).add(axle)
        if exterior_modl is not None and 0 <= r.lod_link < len(links) and links[r.lod_link][1] in ext_ids:
            seen.setdefault((2, ext_ids.index(links[r.lod_link][1])), set()).add(axle)
    axles = {k: (v.pop() if len(v) == 1 else "both") for k, v in seen.items()}
    return HostWheels(hubs, sum(w[1] for w in hubs) / len(hubs), (max(zs) + min(zs)) / 2, full_parts, ext_parts, axles)


# A host with one wheel part for both axles gets a second, rear wheel part when the rear tyre
# it would draw at the front size is this far off Data_Car's rear tyre (research/wheels.md,
# "Rear wheel parts"): 5 mm of radius is 10 mm of arch gap.
REAR_PART_RADIUS = 0.005  # m
REAR_PART_WIDTH = 0.010  # m


def modl_part_lods(modl: bytes, part: int) -> list[tuple[int, list[tuple[bytes, int]]]]:
    """One MODL part's LODs: [(mask, [(submodel UID, flag)])]."""
    count, offset = struct.unpack_from("<II", modl, 0x10 + part * 0x60 + 0x48)
    out = []
    for k in range(count):
        mask, subs, uid_offset, extra_offset = struct.unpack_from("<4I", modl, offset + k * 16)
        out.append(
            (
                mask,
                [
                    (
                        modl[uid_offset + i * 8 : uid_offset + i * 8 + 8],
                        struct.unpack_from("<I", modl, extra_offset + i * 4)[0],
                    )
                    for i in range(subs)
                ],
            )
        )
    return out


def add_modl_part(modl: bytes, source: int, uid: bytes) -> tuple[bytes, int]:
    """The MODL with a copy of part `source` (its box and LOD lists) appended under a new
    part UID. Returns (MODL, the new part's index). Same layout as vanilla and rebuild_modl:
    part records, the LOD table, then all submodel UID lists, then their flags."""
    part_count, _, _, tail = struct.unpack_from("<4I", modl)
    records = [bytearray(modl[0x10 + p * 0x60 : 0x10 + (p + 1) * 0x60]) for p in range(part_count)]
    lods = [modl_part_lods(modl, p) for p in range(part_count)]
    record = bytearray(records[source])
    record[0x40:0x48] = uid
    records.append(record)
    lods.append([(mask, list(subs)) for mask, subs in lods[source]])
    lod_offset = 0x10 + len(records) * 0x60
    entries = [entry for part in lods for entry in part]
    uid_list = lod_offset + len(entries) * 16
    extra_list = uid_list + sum(len(subs) for _, subs in entries) * 8
    out = bytearray(struct.pack("<4I", len(records), len(entries), lod_offset, tail))
    n = 0
    for record, part in zip(records, lods):
        struct.pack_into("<II", record, 0x48, len(part), lod_offset + n * 16)
        out += record
        n += len(part)
    uid_bytes, extra_bytes = bytearray(), bytearray()
    for mask, subs in entries:
        out += struct.pack("<4I", mask, len(subs), uid_list + len(uid_bytes), extra_list + len(extra_bytes))
        for sub_uid, flag in subs:
            uid_bytes += sub_uid
            extra_bytes += struct.pack("<I", flag)
    return bytes(out + uid_bytes + extra_bytes), len(records) - 1


def split_rear_wheel(stream, full: Entry, exterior: Entry, uid_prefix: bytes) -> dict | None:
    """Give a host whose four wheel records share one wheel part a separate rear wheel part,
    as 33 vanilla hosts have (Lamborghinis, Corvette, GT...), so the converter can draw the rear
    wheels at the rear tyre's size.

    The shared part is copied (box and LOD lists) to the end of the full entry's MODL and the
    exterior wheel part to the end of the exterior's, each under a new part UID; the rear wheel
    records then point at the full copy and their LOD links (no vanilla vehicle shares one
    between axles) at the exterior copy. The engine finds parts by UID (research/upvh.md), and the wheel
    records keep their hinges, bodies and wheel indices, so spin and steering are unchanged.
    The edited payloads are set on the entries. Returns a report, or None when the host
    already splits its wheels or its records don't allow the copy."""
    from dsfforza.formats import upvh as upvh_mod

    nonr = child(full, "NONR")
    upvh_entry, modl_entry = child(nonr, "UPVH"), child(nonr, "MODL")
    ext_modl_entry = child(child(exterior, "NONR"), "MODL")
    data = payload(stream, upvh_entry)
    h = upvh_mod.parse(data)
    hubs = [w[:3] for w in h.vec4s("wheels")]
    mid = sum(w[2] for w in hubs) / len(hubs)
    wheels = [r for r in h.records if r.type == 2 and 0 <= r.wheel < len(hubs)]
    front = [r for r in wheels if hubs[r.wheel][2] > mid]
    rear = [r for r in wheels if hubs[r.wheel][2] <= mid]
    links = h.lod_links()
    shared = {r.uid for r in front} & {r.uid for r in rear}
    if not front or not rear or len(shared) != 1 or {r.uid for r in rear} != shared:
        return None  # already split (or not one shared part)
    if any(not 0 <= r.lod_link < len(links) or links[r.lod_link][1] is None for r in rear):
        return None
    if {r.lod_link for r in front} & {r.lod_link for r in rear}:
        return None  # a link shared across axles: no vanilla host has one
    ext_shared = {links[r.lod_link][1] for r in rear}
    if len(ext_shared) != 1 or {links[r.lod_link][1] for r in front} != ext_shared:
        return None
    full_modl, ext_modl = payload(stream, modl_entry), payload(stream, ext_modl_entry)
    full_ids, ext_ids = upvh_mod.modl_part_uids(full_modl), upvh_mod.modl_part_uids(ext_modl)
    (full_uid,), (ext_uid,) = shared, ext_shared
    if full_uid not in full_ids or ext_uid not in ext_ids:
        return None
    uids = Builder(uid_prefix)
    new_full, new_ext = uids.new_uid(), uids.new_uid()
    modl_entry.payload, full_part = add_modl_part(full_modl, full_ids.index(full_uid), new_full)
    ext_modl_entry.payload, ext_part = add_modl_part(ext_modl, ext_ids.index(ext_uid), new_ext)
    out = bytearray(data)
    for r in rear:
        at = upvh_mod.HEADER_SIZE + r.index * upvh_mod.RECORD_SIZE
        out[at : at + 8] = upvh_mod.swap_uid(new_full)
        link = h.offsets["lod_links"] + r.lod_link * 0x10 + 8
        out[link : link + 8] = upvh_mod.swap_uid(new_ext)
    upvh_entry.payload = bytes(out)
    return {
        "full": [full_ids.index(full_uid), full_part],
        "exterior": [ext_ids.index(ext_uid), ext_part],
        "rear_records": [r.index for r in rear],
    }


def _wheel_corners(h):
    """Physical corners of a four-wheel host with one private link per active wheel."""
    hubs = h.vec4s("wheels")
    # Spools 123 and 131 also have inactive type-2 rows with both indices absent.
    wheels = [r for r in h.records if r.type == 2 and (r.wheel, r.lod_link) != (-1, -1)]
    if len(hubs) != 4 or sorted(r.wheel for r in wheels) != [0, 1, 2, 3]:
        return {}
    users = Counter(r.lod_link for r in h.records)
    mid = sum(p[2] for p in hubs) / len(hubs)
    corners = {}
    for r in wheels:
        if not 0 <= r.lod_link < h.counts["lod_links"] or users[r.lod_link] != 1:
            return {}
        x, y, z, _ = hubs[r.wheel]
        if not all(map(math.isfinite, (x, y, z))) or x == 0 or z == mid:
            return {}
        corners[("L" if x > 0 else "R") + ("F" if z > mid else "R")] = r
    return corners if len(corners) == 4 else {}


def _axle_parts(modl: bytes, by_corner: dict[str, bytes | None], *, allow_empty: bool = False) -> dict[str, int]:
    """Require two distinct axle templates, each shared by the two sides."""
    from dsfforza.formats import upvh

    ids = upvh.modl_part_uids(modl)
    front, rear = by_corner["LF"], by_corner["LR"]
    if front == rear or front != by_corner["RF"] or rear != by_corner["RR"]:
        return {}
    # Part zero is the body. Each wheel UID must resolve unambiguously.
    if not ids or any(uid in (None, bytes(8), ids[0]) or ids.count(uid) != 1 for uid in (front, rear)):
        return {}
    parts = {corner: ids.index(uid) for corner, uid in by_corner.items()}
    for part in set(parts.values()):
        lods = modl_part_lods(modl, part)
        if not lods or (not allow_empty and not any(subs for _, subs in lods)):
            return {}
    return parts


def split_wheel_hubs(
    stream,
    full: Entry,
    exterior: Entry,
    interior: Entry,
    uid_seed: bytes,
    *,
    corners: tuple[str, ...],
    allow_empty: bool = False,
) -> dict[str, tuple[int, int]]:
    """Copy a wheel template for one requested side per axle, after the axle split.

    Pass the car's geometry seed and all desired corners (LF, RF, LR, RR)
    in one call. Return corner -> (full, exterior) part indices, or {} without
    edits for an unsupported layout or UID clash. The caller must rebuild the
    copies with independent draw ranges (research/wheels.md, "Per-hub parts").
    Pass ``allow_empty=True`` when splitting an empty generated MODL skeleton
    (``--host-free-hierarchy``) whose LOD submodels are populated later by
    ``rebuild_modl``.
    """
    from dsfforza.formats import upvh

    if not corners or len(uid_seed) != 4:
        return {}
    nonr = child(full, "NONR")
    hierarchy, full_entry = child(nonr, "UPVH"), child(nonr, "MODL")
    ext_entry = child(child(exterior, "NONR"), "MODL")
    h = upvh.parse(payload(stream, hierarchy))
    records = _wheel_corners(h)
    if any(c not in records for c in corners) or len({c[1] for c in corners}) != len(corners):
        return {}
    links = h.lod_links()
    full_modl, ext_modl = payload(stream, full_entry), payload(stream, ext_entry)
    full_parts = _axle_parts(full_modl, {c: r.uid for c, r in records.items()}, allow_empty=allow_empty)
    ext_parts = _axle_parts(ext_modl, {c: links[r.lod_link][1] for c, r in records.items()}, allow_empty=allow_empty)
    if not full_parts or not ext_parts:
        return {}

    # Use conversion.convert's per-car wheel prefix. split_rear_wheel
    # owns counters 1 and 2. Check all three entries, including DRSP resources.
    ids = Builder(uid_seed[:3] + bytes([uid_seed[3] ^ 0x66]), counter=2)
    used = set()
    for entry in (full, interior, exterior):
        resources, parts = upvh.defined_by(stream, entry)
        used.update(resources | parts)
    data = bytearray(h.data)
    result = {}
    for corner in corners:
        r = records[corner]
        full_uid, ext_uid = ids.new_uid(), ids.new_uid()
        if full_uid in used or ext_uid in used:
            return {}
        full_modl, full_part = add_modl_part(full_modl, full_parts[corner], full_uid)
        ext_modl, ext_part = add_modl_part(ext_modl, ext_parts[corner], ext_uid)
        at = upvh.HEADER_SIZE + r.index * upvh.RECORD_SIZE
        link = h.offsets["lod_links"] + r.lod_link * 0x10 + 8
        data[at : at + 8] = upvh.swap_uid(full_uid)
        data[link : link + 8] = upvh.swap_uid(ext_uid)
        result[corner] = full_part, ext_part
    hierarchy.payload, full_entry.payload, ext_entry.payload = bytes(data), full_modl, ext_modl
    return result


_IDENTITY_BODY_ROT = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)


def _record_reachable(h, parents: list[int | None], index: int) -> bool:
    """True if every ancestor of ``index`` has non-zero +0x0C flags (Driver.exe
    0088EFB4..EFCB skips a record's subtree when +0x0C is zero)."""
    parent = parents[index]
    while parent is not None:
        if struct.unpack_from("<I", h.records[parent].raw, 0x0C)[0] == 0:
            return False
        parent = parents[parent]
    return True


def _wheel_pdl_centre(upvh: bytes, h, collision: int) -> tuple[float, float, float] | None:
    """Local centre c_pdl (primitive +0x30) of a single-cylinder wheel PDL model,
    (0, 0, 0) when unbound, or None when the bound collision model is not a cylinder."""
    if collision < 0:
        return (0.0, 0.0, 0.0)
    if h.pdl_size <= 0:
        return None
    at = h.pdl_offset + 0x10 + collision
    if at + 0x70 > len(upvh):
        return None
    n_prims = struct.unpack_from("<I", upvh, at + 12)[0]
    prim_type = upvh[at + 0x10 + 0x44]
    ext_z = struct.unpack_from("<f", upvh, at + 0x10 + 0x58)[0]
    if n_prims != 1 or prim_type != 1 or ext_z != 0.0:
        return None
    return struct.unpack_from("<3f", upvh, at + 0x10 + 0x30)


def patch_hubs(
    upvh: bytes,
    front_z: float,
    rear_z: float,
    half_track: float,
    hub_y: float,
    rear_half_track: float | None = None,
    rear_hub_y: float | None = None,
    *,
    middle: tuple[float, float] | None = None,
) -> tuple[bytes, int]:
    """Move the wheel hubs to (+-half_track, hub_y, front_z/rear_z) in the
    host's hierarchy: the wheel table, every hinge pivot within 10 cm of a hub
    (the wheel hinges and the steering knuckles next to the front hubs, Desanne
    hinges 3 to 6, 14, 15), which move with their hub, and every reachable
    indexed wheel record's rigid body.

    Driver.exe uses a wheel body transform M_body = [R, 0; b, 1] in two ways
    (research/wheels.md, "Wheel body center"):
      - 0088E549 populates spec +0x3800 (Havok raycast/contact hardpoints via
        004155F0 and resting height via 005B3B30/0088F595) from -b directly,
        ignoring R;
      - 008828F7 / 00882BD6 (DetachWheel) inverts M_body to place the rolling
        PDL cylinder (local centre c_pdl, axis +-X) and composes M_hub * M_body
        = [Q R, 0; W R + b, 1] for the detached visual wheel mesh.
    For a recentered replacement wheel at hub W, the unique simultaneous
    solution is R = I and b = c_pdl - W, applied by explicit indexed type-2
    ownership (leaving unbound r.wheel < 0 records on hosts 123/131 untouched).
    rear_half_track / rear_hub_y: the rear axle's, when it differs (Veyron: rear
    track outer 2.003 with 365 mm tyres against 1.999 with 265 mm at the front)."""
    from dsfforza.formats import upvh as upvh_mod

    h = upvh_mod.parse(upvh)
    data = bytearray(upvh)
    hubs = [w[:3] for w in h.vec4s("wheels")]
    # Six-wheel truck UPVH tables have three left/right pairs. Their table
    # order varies (284 and 286), so select the middle pair by longitudinal rank.
    middle_ids = sorted(range(len(hubs)), key=lambda i: hubs[i][2])[2:4] if middle else []
    moves = []  # (old hub, offset)
    for n, (x, y, z) in enumerate(hubs):
        front = z > sum(w[2] for w in hubs) / len(hubs)
        new = (
            math.copysign(half_track if front or rear_half_track is None else rear_half_track, x),
            hub_y if front or rear_hub_y is None else rear_hub_y,
            front_z if front else rear_z,
        )
        if n in middle_ids:
            new = (math.copysign(middle[0], x), rear_hub_y if rear_hub_y is not None else hub_y, middle[1])
        moves.append(((x, y, z), tuple(b - a for a, b in zip((x, y, z), new))))
        struct.pack_into("<3f", data, h.offsets["wheels"] + n * 0x20, *new)
    patched = len(hubs)

    def offset_near(p) -> tuple | None:
        best = min(moves, key=lambda m: math.dist(p, m[0]))
        return best[1] if math.dist(p, best[0]) < 0.1 else None

    for n in range(h.counts["hinges"]):
        at = h.offsets["hinges"] + n * 0x30
        pivot = struct.unpack_from("<3f", data, at)
        d = offset_near(pivot)
        if d is not None:
            struct.pack_into("<3f", data, at, *(p + o for p, o in zip(pivot, d)))
            patched += 1

    parents = upvh_mod.parents(h)
    body_users = Counter(r.body for r in h.records if r.body >= 0)
    wheel_users = Counter(r.wheel for r in h.records if r.type == 2 and r.wheel >= 0)
    for r in h.records:
        if r.type != 2 or not (0 <= r.wheel < len(hubs)) or not (0 <= r.body < h.counts["bodies"]):
            continue
        if body_users[r.body] != 1 or wheel_users[r.wheel] != 1:
            continue
        if not _record_reachable(h, parents, r.index):
            continue
        c_pdl = _wheel_pdl_centre(upvh, h, r.collision)
        if c_pdl is None:
            continue
        wx, wy, wz = struct.unpack_from("<3f", data, h.offsets["wheels"] + r.wheel * 0x20)
        at = h.offsets["bodies"] + r.body * 0xB0
        struct.pack_into("<12f", data, at, *_IDENTITY_BODY_ROT)
        struct.pack_into("<4f", data, at + 0x30, c_pdl[0] - wx, c_pdl[1] - wy, c_pdl[2] - wz, 1.0)
        patched += 1
    return bytes(data), patched


def fit_wheel_collision(upvh: bytes, front: tuple[float, float], rear: tuple[float, float]) -> tuple[bytes, int]:
    """Size each wheel record's collision model (PDL, record +0x20: one cylinder primitive,
    extents (half width, radius, 0) about the hub) to the tyre drawn on that axle,
    front/rear = (radius, width). The engine places a drawn wheel where its cylinder meets
    the road, so a port drawing a Forza tyre on its host's cylinder had the tyre reach below
    the road by the radius difference: the Hummer H1 Alpha's 0.468 m tyres on the Audi Q7's
    0.386 m cylinders sank 8 cm (research/wheels.md, "Tyres in the
    road"). Vanilla sizes them to its own tyres: radius equal on 132 of 140 vehicles, width
    1.005 x the tyre's (median). The header radius is the primitive's bounding sphere,
    sqrt(x^2 + 2 y^2), as vanilla's. A model of another shape is left as it is. Returns the
    patched UPVH and the number of models sized."""
    from dsfforza.formats import upvh as upvh_mod

    h = upvh_mod.parse(upvh)
    data = bytearray(upvh)
    hubs = [w[:3] for w in h.vec4s("wheels")]
    mid = sum(w[2] for w in hubs) / len(hubs) if hubs else 0.0
    base = h.pdl_offset + 0x10
    done = set()
    for r in h.records:
        if r.wheel < 0 or r.wheel >= len(hubs) or r.collision < 0:
            continue
        at = base + r.collision
        if at in done:
            continue
        n = struct.unpack_from("<I", data, at + 12)[0]
        ext = struct.unpack_from("<3f", data, at + 0x10 + 0x50)
        if n != 1 or ext[2] != 0.0:
            continue
        radius, width = front if hubs[r.wheel][2] > mid else rear
        struct.pack_into("<2f", data, at + 0x10 + 0x50, width / 2, radius)
        struct.pack_into("<f", data, at + 8, math.sqrt((width / 2) ** 2 + 2 * radius**2))
        done.add(at)
    return bytes(data), len(done)


# y of the VO3D camera mounts (a vec3 per camera index, research/handling.md "Driver aids,
# steering, cameras"): chase 300..302, bumper 327..329, bonnet 535..537 and the unmeasured ones.
CAMERA_MOUNT_Y = (301, 304, 328, 338, 341, 395, 536, 550, 553)


def settle_wheels(stream, full: Entry, log=print) -> dict:
    """Lower each axle's hubs by the wheel offset the engine draws at rest, so that at rest
    the wheels sit where Forza has them (research/wheels.md, "Wheel clearance").

    The engine draws a wheel `up` above its hub-table position at rest
    (wheel_clearance.rest_offsets: the static compression against VO3D p25, the dead zone
    below p4, the axle's load and spring scale), and the body settles by the same amount.
    convert() puts the hubs on Forza's static pose, so a port sat that much low on its
    wheels: 39 mm at the front of the #2 Audi A4 DTM, whose race-car arches leave less room
    than that.

    Runs on the final VO3D (after the handling). The CoG height p30 (and p599) comes down
    with the hubs by the axles' mean, so the physics, which sees the hierarchy relative to
    the CoG, is unchanged and the body rises; the VO3D camera mounts rise with it."""
    from dsfforza.convert.forza2dsf.wheels import rest_offsets
    from dsfforza.formats import upvh as upvh_mod
    from dsfforza.formats.vo3d import VO3D

    nonr = child(full, "NONR")
    upvh_entry, vo3d_entry = child(nonr, "UPVH"), child(nonr, "VO3D")
    data = payload(stream, upvh_entry)
    vo3d = VO3D.parse(payload(stream, vo3d_entry))
    hubs = [w[:3] for w in upvh_mod.parse(data).vec4s("wheels")]
    if len(hubs) == 6:
        # rest_offsets models two axles. Keep the scene pose for three axles.
        return {"skipped": "three axles"}
    mid = sum(h[2] for h in hubs) / len(hubs)
    front = [h for h in hubs if h[2] > mid]
    rear = [h for h in hubs if h[2] <= mid]

    def mean(values):
        values = list(values)
        return sum(values) / len(values)

    front_z, rear_z = mean(h[2] for h in front), mean(h[2] for h in rear)
    up = rest_offsets(vo3d.params, front_z, rear_z)
    report = {"front_mm": round(up["front"] * 1000, 1), "rear_mm": round(up["rear"] * 1000, 1)}
    if max(abs(up["front"]), abs(up["rear"])) < 0.001:
        return report
    upvh_entry.payload, patched = patch_hubs(
        data,
        front_z,
        rear_z,
        mean(abs(h[0]) for h in front),
        mean(h[1] for h in front) - up["front"],
        mean(abs(h[0]) for h in rear),
        mean(h[1] for h in rear) - up["rear"],
    )
    drop = (up["front"] + up["rear"]) / 2
    vo3d.params[30] = vo3d.get(30) - drop  # the engine's default when the VO3D has none
    if 599 in vo3d.params:
        vo3d.params[599] -= drop
    # The car's frame (where the VO3D camera mounts are measured from) follows the physics:
    # it sinks against the body with the CoG, so the mounts the VO3D sets go up with the body
    # (the head camera, a hierarchy marker, logs 40 mm higher in that frame after a 36 mm
    # drop).
    for pid in CAMERA_MOUNT_Y:
        if pid in vo3d.params:
            vo3d.params[pid] += drop
    vo3d_entry.payload = vo3d.build()
    report.update({"hubs_patched": patched, "cog_drop_mm": round(drop * 1000, 1)})
    log(
        f"  wheels settled: hubs lowered {report['front_mm']:g} mm front, {report['rear_mm']:g} mm rear "
        f"(the engine's rest offset), CoG p30 by {report['cog_drop_mm']:g} mm"
    )
    return report
