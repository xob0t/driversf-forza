"""Load renderable scenes and silhouettes from vehicle archives or individual car chunks."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

from dsfforza.convert.dsf_common import TYRE_UIDS, WHEEL_BLUR_UIDS
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.game.car_render.archive import (
    _CACHE_LOCK,
    _decode_texture,
    _ensure_maco_parsed,
    _face_normals,
    _fades_in,
    _parse_drsp_shallow,
    _parse_vehc_nonr,
    _parse_vehc_shallow,
    _quat_matrix,
    _shallow_archive,
    _shared,
    _submodel_s9,
    _submodel_triangles,
)
from dsfforza.game.car_render.materials import (
    _GLOBAL_MAT_UIDS,
    _OPTICS_MARP_PARAMS,
    _base_texture_uid,
    _chassis_culls_backfaces,
    _configure_vehicle_material,
    _marp_params,
    _optics_from_info,
)
from dsfforza.game.car_render.model import (
    CHROME_UIDS,
    GLASS_UIDS,
    INTERIOR_GLASS_UIDS,
    PAINT_KINDS,
    PAINT_UIDS,
    TRIM_UIDS,
    LampInfo,
    Material,
    Optics,
    Scene,
)
from dsfforza.game.car_render.paint import (
    _rest_hubs,
    _silhouette_hubs,
    _upright_offsets,
    _wheel_instances,
    _wheel_part_hubs,
    paint_colour,
)


def load_scene(
    archive: Path | tuple[Path, Path],
    spool_id: int,
    entries=None,
    interior: bool = True,
    entry: str = "exterior",
    mask: int | None = None,
    physical: bool = False,
    *,
    palette_index: int | None = None,
    base_index: int | None = None,
) -> Scene:
    """The clean exterior (kind 2) with its wheel part on every UPVH hub, and the
    interior (kind 1) without its glass and gauge needles.

    `archive`: a merged `.sp` archive Path, or `(vanilla_sp, car_chunk)` to read the
    car's VEHC entries straight from its `.chnk` file and shared materials/textures
    from `vanilla_sp` without writing a merged shard archive.

    entry "full": the full entry (kind 0) instead, part 0 and the wheel parts at LOD
    mask `mask` (default FULL_MASK; the per-panel damage parts repeat part 0);
    "interior": the interior entry alone, with its glass and needles (the cockpit view).
    physical: materials as their DSF programs draw them (dsf_shading) and every
    triangle's lamp (Scene.lamp, from vertex semantic 9 byte 2 and the full entry's
    light table), for render_compare.
    palette_index selects an SPSP (default first). Its Tint3.w - Tint2.w selects
    the base sheet independently of the row number. base_index overrides just
    that sheet for previews, with unbound or out-of-range indices using sheet 0."""

    from dsfforza.formats import chnk

    if isinstance(archive, tuple):
        vanilla_sp, chunk_path = Path(archive[0]), Path(archive[1])
        with (
            vanilla_sp.open("rb") as v_raw,
            chunk_path.open("rb") as c_raw,
            chnk.mapped_view(v_raw) as v_stream,
            chnk.mapped_view(c_raw) as c_stream,
        ):
            return _load_scene_direct(
                vanilla_sp,
                v_stream,
                chunk_path,
                c_stream,
                interior=interior,
                entry=entry,
                mask=mask,
                physical=physical,
                palette_index=palette_index,
                base_index=base_index,
            )
    archive = Path(archive)
    with archive.open("rb") as raw_stream, chnk.mapped_view(raw_stream) as stream:
        return _load_scene(
            archive,
            stream,
            spool_id,
            entries,
            interior,
            entry,
            mask,
            physical,
            palette_index=palette_index,
            base_index=base_index,
        )


def load_silhouette(archive: Path, spool_id: int) -> Scene:
    """Clean exterior (kind 2) and rest-hub wheels, positions only (no texture or material
    decoding): the minimal Scene needed by coverage()."""
    from dsfforza.formats import chnk
    from dsfforza.formats import vehicle_mesh as vm

    archive = Path(archive)
    with archive.open("rb") as raw_stream, chnk.mapped_view(raw_stream) as stream:
        root_entries, by_id = _shallow_archive(archive, stream)
        entries = list(root_entries)
        idx0 = by_id[spool_id]
        idx2 = by_id[spool_id + 2000]
        entries[idx0] = full = _parse_vehc_nonr(stream, root_entries[idx0])
        entries[idx2] = ext = _parse_vehc_shallow(stream, root_entries[idx2], need_mesh=True)
        hubs, part_hubs, upright_offsets = _silhouette_hubs(stream, full, ext)
    _, mesh = vm.load(archive, idx2, entries)
    cache: dict = {}
    seen: set = set()
    parts_pos: list[np.ndarray] = []
    for p, part in enumerate(mesh.parts):
        subs = [mesh.submodels[n] for lod in part.lods for n in lod.submodels]
        on = _wheel_instances(hubs, part_hubs, p, kind=2)
        for sub in subs:
            key = (sub.vertex_buffer, sub.index_buffer, sub.first_index, sub.index_count, sub.base_vertex)
            if key in seen or (on and _fades_in(mesh, sub, cache)):
                continue
            seen.add(key)
            pos, _, _, _ = _submodel_triangles(
                mesh, sub, cache, positions_only=True, upright_offsets=None if on else upright_offsets
            )
            if not len(pos):
                continue
            if on:
                parts_pos.extend(pos @ _quat_matrix(q).T + hub for hub, q in on)
            else:
                parts_pos.append(pos)
    all_pos = np.concatenate(parts_pos).astype(np.float32)
    n = len(all_pos)
    return Scene(
        all_pos,
        np.zeros((n, 3, 3), np.float32),
        np.zeros((n, 3, 2), np.float32),
        np.zeros((n, 3), np.float32),
        np.zeros(n, np.int32),
        [Material("paint", None, np.ones(3, np.float32))],
    )


FULL_MASK = 4  # the full entry's finest detail LOD (masks 4, 8, 16; 1 is the shadow)


def light_table(stream, full) -> dict[int, LampInfo]:
    """Light byte (light id + 1) -> its lamp, from the full entry's UPVH light table."""
    from dsfforza.convert import lights

    out = {}
    for row in lights.read_table(payload(stream, child(child(full, "NONR"), "UPVH"))):
        out[row["id"] + 1] = LampInfo(row["flags"] >> 24, (row["flags"] >> 16) & 0xFF)
    return out


def _load_scene_direct(
    vanilla_sp: Path,
    v_stream,
    chunk_path: Path,
    c_stream,
    *,
    interior: bool,
    entry="exterior",
    mask=None,
    physical: bool = False,
    palette_index: int | None = None,
    base_index: int | None = None,
) -> Scene:
    """Load a car directly from `(vanilla_sp, chunk_path)` without writing a merged shard."""
    from dsfforza.formats.chnk import read_chunk

    root_entries, _ = _shallow_archive(vanilla_sp, v_stream)
    shared_macos, shared_mats, shared_tex, decoded = _shared(vanilla_sp, v_stream, root_entries)
    chunk_entries = read_chunk(c_stream, 0, depth=0).entries
    lazy_ext = entry == "exterior" and not interior and len(chunk_entries) >= 3
    kinds: dict[int, object] = {}
    deferred: dict[int, object] = {}
    for k in range(min(3, len(chunk_entries))):
        if lazy_ext and k == 0:
            vehc = _parse_vehc_nonr(c_stream, chunk_entries[k])
            chunk_entries[k] = kinds[k] = vehc
            deferred[k] = vehc
        elif lazy_ext and k == 1:
            deferred[k] = chunk_entries[k]
        else:
            vehc = _parse_vehc_shallow(c_stream, chunk_entries[k], need_mesh=True)
            chunk_entries[k] = kinds[k] = vehc
    index = {k: k for k in range(min(3, len(chunk_entries)))}
    return _build_scene(
        chunk_path,
        c_stream,
        chunk_entries,
        kinds,
        index,
        v_stream,
        shared_macos,
        shared_mats,
        shared_tex,
        decoded,
        interior=interior,
        entry=entry,
        mask=mask,
        physical=physical,
        palette_index=palette_index,
        base_index=base_index,
        deferred_kinds=deferred,
    )


def _load_scene(
    archive: Path,
    stream,
    spool_id: int,
    entries,
    interior: bool,
    entry="exterior",
    mask=None,
    physical=False,
    *,
    palette_index: int | None = None,
    base_index: int | None = None,
) -> Scene:
    from dsfforza.formats import upvh as uv
    from dsfforza.formats.chnk import Entry

    deferred: dict[int, Entry] = {}
    if entries is None:
        root_entries, by_id = _shallow_archive(archive, stream)
        entries = list(root_entries)
        kinds: dict[int, Entry] = {}
        index: dict[int, int] = {}
        lazy_ext = entry == "exterior" and not interior
        for kind in (0, 1, 2):
            sid = spool_id + kind * 1000
            if sid in by_id:
                idx = by_id[sid]
                index[kind] = idx
                if lazy_ext and kind == 0:
                    vehc = _parse_vehc_nonr(stream, root_entries[idx])
                    entries[idx] = kinds[kind] = vehc
                    deferred[kind] = vehc
                elif lazy_ext and kind == 1:
                    deferred[kind] = root_entries[idx]
                else:
                    vehc = _parse_vehc_shallow(stream, root_entries[idx], need_mesh=True)
                    entries[idx] = kinds[kind] = vehc
    else:
        kinds = uv.entries_for(stream, entries, spool_id, None)
        index = {k: entries.index(v) for k, v in kinds.items()}
    shared_macos, shared_mats, shared_tex, decoded = _shared(archive, stream, entries)
    return _build_scene(
        archive,
        stream,
        entries,
        kinds,
        index,
        stream,
        shared_macos,
        shared_mats,
        shared_tex,
        decoded,
        interior=interior,
        entry=entry,
        mask=mask,
        physical=physical,
        palette_index=palette_index,
        base_index=base_index,
        deferred_kinds=deferred,
    )


def _build_scene(
    mesh_archive: Path,
    stream,
    entries,
    kinds: dict,
    index: dict[int, int],
    shared_stream,
    shared_macos: dict,
    shared_mats: dict,
    shared_tex: dict,
    decoded: dict,
    *,
    interior: bool,
    entry="exterior",
    mask=None,
    physical: bool = False,
    palette_index: int | None = None,
    base_index: int | None = None,
    deferred_kinds: dict | None = None,
) -> Scene:
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats import upvh as uv
    from dsfforza.formats import vehicle_mesh as vm

    texc_entries: dict[bytes, object] = {}
    maco_entries: dict[bytes, object] = {}
    textures: dict[bytes, np.ndarray] = {}
    infos: dict[bytes, dict] = {}
    deferred = dict(deferred_kinds or {})

    def _index_drsp(vehc, *, overwrite: bool) -> None:
        mdxn = child(vehc, "MDXN")
        if mdxn.children is None:
            mdxn = _parse_drsp_shallow(stream, mdxn, need_mesh=False)
            vehc.children = [mdxn if c.tag == "MDXN" else c for c in vehc.children]
        for e in child(mdxn, "DRSP").children:
            if e.tag == "TEXC":
                u = payload(stream, child(e, "UIDC"))[:8]
                if overwrite or u not in texc_entries:
                    texc_entries[u] = e
            elif e.tag == "MACO":
                u = payload(stream, child(e, "MAHE"))[:8]
                if overwrite or u not in maco_entries:
                    maco_entries[u] = e

    # Index already-parsed VEHC DRSPs in ascending kind order (later kind wins, matching 0 < 1 < 2).
    for k, vehc in kinds.items():
        if k not in deferred:
            _index_drsp(vehc, overwrite=True)

    def _load_deferred() -> None:
        if not deferred:
            return
        # Load missing kinds in descending precedence (1 then 0) without overwriting kind 2 entries.
        for k in sorted(deferred, reverse=True):
            raw = deferred.pop(k)
            if raw.children is None:
                vehc = _parse_vehc_shallow(stream, raw, need_mesh=False)
                entries[index[k]] = kinds[k] = vehc
            else:
                vehc = raw
            _index_drsp(vehc, overwrite=False)

    def _shared_mat_info(uid: bytes) -> dict | None:
        info = shared_mats.get(uid)
        if info is not None:
            return info
        with _CACHE_LOCK:
            info = shared_mats.get(uid)
            if info is not None:
                return info
            e = shared_macos.get(uid)
            if e is None:
                return None
            e = _ensure_maco_parsed(shared_stream, e)
            shared_macos[uid] = e
            info = dm.material_info(shared_stream, e)
            shared_mats[uid] = info
            return info

    def _material_info(uid: bytes) -> dict | None:
        info = infos.get(uid)
        if info is not None:
            return info
        e = maco_entries.get(uid)
        if e is None and deferred and uid not in _GLOBAL_MAT_UIDS:
            _load_deferred()
            e = maco_entries.get(uid)
        if e is None:
            return _shared_mat_info(uid)
        e = _ensure_maco_parsed(stream, e)
        maco_entries[uid] = e
        info = dm.material_info(stream, e)
        if physical and dm.material_kind(info) == dm.CHASSIS:
            info["cull_backfaces"] = _chassis_culls_backfaces(stream, e)
        if physical or bool(info["params"] & _OPTICS_MARP_PARAMS):
            info["floats"], info["vec4s"], info["tex_uids"] = _marp_params(stream, e)
        infos[uid] = info
        return info

    def _texc_entry(uid: bytes):
        e = texc_entries.get(uid)
        if e is None and deferred and uid not in shared_tex:
            _load_deferred()
            e = texc_entries.get(uid)
        return e

    def texture_of(uid: bytes):
        info = _material_info(uid)
        if not info or not info["textures"]:
            return None, False
        t = _base_texture_uid(info, sheet)
        te = _texc_entry(t)
        if te is not None:
            if t not in textures:
                textures[t] = _decode_texture(stream, te)
            return textures[t], False
        if t in shared_tex:
            tex = decoded.get(t)
            if tex is None:
                with _CACHE_LOCK:
                    tex = decoded.get(t)
                    if tex is None:
                        tex = decoded[t] = _decode_texture(shared_stream, shared_tex[t])
            return tex, True
        return None, False

    if palette_index is None and physical:
        palette_index = 0
    car_paint = paint_colour(stream, kinds[0], palette_index)
    sheet = car_paint.base_index if base_index is None else base_index
    metallic = car_paint.metallic
    h = uv.parse(payload(stream, child(child(kinds[0], "NONR"), "UPVH")))
    # Models whose type-1 records all have vmask (+0x32) == 0 are hidden at rest
    # by Driver.exe 0088CD83 / 008A456B / 008A3D6E (e.g. FM4 raised pop-up pods
    # when Headlights are off, #122). Skip them in static stowed renders.
    model_vmasks: dict[int, int] = {}
    for r in h.records:
        if r.type == 1 and r.model >= 0:
            model_vmasks[r.model] = model_vmasks.get(r.model, 0) | struct.unpack_from("<H", r.raw, 0x32)[0]
    hidden_models = frozenset(m for m, vm_bits in model_vmasks.items() if vm_bits == 0)
    hubs = []
    for i in range(h.counts["wheels"]):
        o = h.offsets["wheels"] + i * 0x20
        hubs.append(
            (np.array(struct.unpack_from("<3f", h.data, o), np.float32), struct.unpack_from("<4f", h.data, o + 16))
        )
    hubs = _rest_hubs(stream, kinds[0], hubs)
    upright_offsets = _upright_offsets(h, hubs)
    wheel_kind = 0 if entry == "full" else 2
    part_ids = uv.modl_part_uids(payload(stream, child(child(kinds[wheel_kind], "NONR"), "MODL")))
    part_hubs = _wheel_part_hubs(h, part_ids, kind=wheel_kind)
    paint_lin = np.array(car_paint.c2, np.float32)
    lamp_of = light_table(stream, kinds[0]) if physical else {}

    materials: list[Material] = []
    mat_index: dict = {}

    def weave_texture(info, param_name="g_texWeaveMap"):
        normal_uid = info.get("tex_uids", {}).get(param_name)
        if normal_uid is None:
            return None
        te = _texc_entry(normal_uid)
        if te is None:
            return None
        if normal_uid not in textures:
            textures[normal_uid] = _decode_texture(stream, te)
        return textures[normal_uid]

    def _classify_material(
        uid: bytes, info: dict, name: str, *, inside: bool, wheel: bool
    ) -> tuple[str, Optics | None]:
        optics = _optics_from_info(info)
        if optics is not None:
            return optics
        if uid in PAINT_UIDS:
            return ("metallic" if metallic else "paint"), None
        if uid in GLASS_UIDS or uid in INTERIOR_GLASS_UIDS:
            return "glass", None
        if uid in TRIM_UIDS:
            return "trim", None
        if uid in TYRE_UIDS:
            return "tyre", None
        if uid in WHEEL_BLUR_UIDS:
            return "wheel", None
        if uid in CHROME_UIDS:
            return "chrome", None
        if inside:
            return "interior", None
        if "_lights" in name:
            return "lights", None
        return ("wheel" if wheel else "textured"), None

    def material(uid: bytes, inside: bool, wheel: bool) -> int:
        info = _material_info(uid) or {"path": ""}
        name = info["path"].lower().replace("\\", "/").rsplit("/", 1)[-1]
        kind, opt = _classify_material(uid, info, name, inside=inside, wheel=wheel)
        key = (uid, kind)
        if key not in mat_index:
            if kind == "glass" and not physical and uid not in INTERIOR_GLASS_UIDS:
                tex, packed = None, False
            else:
                tex, packed = texture_of(uid)
            # GPCH 20/33/41/66/96/104 all bind their SSIC diffuse map (0/142 vanilla
            # cars lack a texture on any non-paint, non-glass class). When a synthetic
            # or malformed material has no texture, use neutral white (1, 1, 1) (D3D9
            # unbound-sampler identity), paint_lin for paint, and zero for glass.
            base = {"paint": paint_lin, "metallic": paint_lin, "glass": np.zeros(3, np.float32)}.get(
                kind, np.ones(3, np.float32)
            )
            mat_index[key] = len(materials)
            emit_tex = None
            if opt is not None and opt.mode == "cover" and opt.emit_max > 0.0:
                et_uid = info.get("tex_uids", {}).get("g_texCoverEmitMap")
                et_e = _texc_entry(et_uid) if et_uid is not None else None
                if et_e is not None:
                    if et_uid not in textures:
                        textures[et_uid] = _decode_texture(stream, et_e)
                    emit_tex = textures[et_uid]
            m = Material(
                kind,
                tex,
                np.asarray(base, np.float32),
                packed,
                car_paint if kind in PAINT_KINDS else None,
                optics=opt,
                emit_texture=emit_tex,
                glass_texkill=uid in GLASS_UIDS or uid in INTERIOR_GLASS_UIDS,
            )
            _configure_vehicle_material(m, uid, info, name, texture_of, car_paint, physical=physical)
            if m.trim and m.trim.mode[3]:
                m.weave = weave_texture(info)
            if m.emboss is not None:
                m.normal_map = weave_texture(info, "g_texNormalMap")
            materials.append(m)
        return mat_index[key]

    parts_pos, parts_nrm, parts_uv, parts_ao, parts_mat, parts_in, parts_lamp = [], [], [], [], [], [], []
    parts_wheel, parts_torder = [], []
    fibres = {}
    tangents = {}
    lamps: list[LampInfo] = []
    lamp_index: dict[int, int] = {}

    def add(pos, nrm, uvs, ao, m, inside=False, s9=None, wheel=False, t_order=-1):
        if not len(pos):
            return
        parts_in.append(np.full(len(pos), inside))
        parts_wheel.append(np.full(len(pos), wheel))
        parts_torder.append(np.full(len(pos), t_order, np.int32))
        parts_pos.append(pos)
        parts_nrm.append(nrm if nrm is not None else _face_normals(pos))
        parts_uv.append(uvs)
        parts_ao.append(ao)
        parts_mat.append(np.full(len(pos), m, np.int32))
        lamp = np.full(len(pos), -1, np.int32)
        if s9 is not None and lamp_of:
            byte = s9[:, :, 2].max(axis=1)
            for b in np.unique(byte[byte > 0]):
                b = int(b)
                if b in lamp_of and b not in lamp_index:
                    lamp_index[b] = len(lamps)
                    lamps.append(lamp_of[b])
                if b in lamp_index:
                    lamp[byte == b] = lamp_index[b]
        parts_lamp.append(lamp)

    if entry == "interior":
        order = (1,) if 1 in index else ()
    elif entry == "full":
        order = (0, 1) if interior and 1 in index else (0,)
    else:
        order = (2, 1) if interior and 1 in index else (2,)
    for kind in order:
        _, mesh = vm.load(mesh_archive, index[kind], entries)
        cache, seen = {}, set()
        for p, part in enumerate(mesh.parts):
            lods = [lod for lod in part.lods if lod.mask == (mask or FULL_MASK)] if kind == 0 else part.lods
            sub_entries = [
                (mesh.submodels[n], sub_idx if ex == 7 else -1)
                for lod in lods
                for sub_idx, (n, ex) in enumerate(zip(lod.submodels, lod.extra))
            ]
            on = _wheel_instances(hubs, part_hubs, p, kind=kind)
            wheel = bool(on)
            if kind == 0 and p != 0 and not wheel:
                continue  # damage panel parts and chassis variants: part 0 again
            for sub, t_order in sub_entries:
                # Include sub.material so twin FORZA_LensMultiply / FORZA_LensReflect submodels
                # sharing one VB/IB slice both stay in the scene.
                key = (
                    sub.vertex_buffer,
                    sub.index_buffer,
                    sub.first_index,
                    sub.index_count,
                    sub.base_vertex,
                    sub.material,
                )
                if key in seen:
                    continue  # parts that list the same geometry (exterior parts 0 and 1)
                seen.add(key)
                if (
                    kind == 1
                    and entry != "interior"
                    and (
                        sub.material in GLASS_UIDS
                        or sub.material in INTERIOR_GLASS_UIDS
                        or mesh.vertex_buffers[sub.vertex_buffer].stride == 20
                    )
                ):
                    continue  # the exterior glass covers the cabin; needles are tiny
                if wheel and _fades_in(mesh, sub, cache):
                    continue  # the speed-blur disc: drawn only as the wheel spins (#221)
                m = material(sub.material, kind == 1, wheel)
                fibre = [] if materials[m].weave is not None else None
                tangent = [] if (materials[m].emboss is not None and not wheel) else None
                pos, nrm, uvs, ao = _submodel_triangles(
                    mesh,
                    sub,
                    cache,
                    fibre=fibre,
                    tangent=tangent,
                    upright_offsets=upright_offsets if not wheel and kind != 1 else None,
                )
                s9 = _submodel_s9(mesh, sub, cache) if (physical or hidden_models) else None
                # Driver.exe 008A456B / 008A3D6E zeroes g_PanelTransforms[slot] for every
                # vmask==0 model and uploads that exact table to kind 0, kind 1 (0x40), and
                # kind 2 draws (008AA570 / 008A8180), so hidden models stay hidden at rest in kind 1 too.
                if hidden_models and s9 is not None and not wheel:
                    keep = ~np.isin(s9[:, 0, 1], list(hidden_models))
                    if not keep.any():
                        continue
                    if not keep.all():
                        pos = pos[keep]
                        nrm = None if nrm is None else nrm[keep]
                        uvs = uvs[keep]
                        ao = ao[keep]
                        s9 = s9[keep]
                        if fibre:
                            fibre[0] = fibre[0][keep]
                        if tangent:
                            tangent[0] = tangent[0][keep]
                if fibre:
                    fibres[len(parts_pos)] = fibre[0]
                if tangent:
                    tangents[len(parts_pos)] = tangent[0]
                if not physical:
                    s9 = None
                if wheel:
                    for hub, q in on:
                        r = _quat_matrix(q)
                        add(pos @ r.T + hub, None if nrm is None else nrm @ r.T, uvs, ao, m, wheel=True)
                else:
                    add(pos, nrm, uvs, ao, m, kind == 1, s9, t_order=t_order if kind != 1 else -1)
    # Ensure any light_byte referenced by v4 FORZA_LampCover uniform slots is registered in lamps.
    if physical and lamp_of:
        for mat in materials:
            opt = mat.optics
            if opt is not None and opt.cover_v4:
                for sl in (*opt.cover_slot_l, *opt.cover_slot_r):
                    b = int(round(sl))
                    if b > 0 and b in lamp_of and b not in lamp_index:
                        lamp_index[b] = len(lamps)
                        lamps.append(lamp_of[b])
    return Scene(
        np.concatenate(parts_pos).astype(np.float32),
        np.concatenate(parts_nrm).astype(np.float32),
        np.concatenate(parts_uv).astype(np.float32),
        np.concatenate(parts_ao).astype(np.float32),
        np.concatenate(parts_mat),
        materials,
        np.concatenate(parts_in),
        np.concatenate(parts_lamp) if physical else None,
        lamps if physical else None,
        None,
        {
            "hubs": hubs,
            "part_hubs": part_hubs,
            "paint": car_paint,
            "entry": entry,
            "mask": mask,
            "wheel": np.concatenate(parts_wheel),  # (T,): on a wheel part (set on the hubs)
            "lamp_by_byte": dict(lamp_index),
        },
        np.concatenate(parts_torder),
        np.concatenate([fibres[i] if i in fibres else np.zeros_like(p) for i, p in enumerate(parts_pos)])
        if fibres
        else None,
        np.concatenate(
            [tangents[i] if i in tangents else np.zeros((*p.shape[:2], 4), np.float32) for i, p in enumerate(parts_pos)]
        )
        if tangents
        else None,
    )
