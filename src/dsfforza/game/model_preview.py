"""Pack a garage or driver-eye scene for the Web Builder's local WebGL viewer.

A little-endian u32 gives the byte length of the space-padded UTF-8 JSON
header. The payload starts on the next 4-byte boundary with drawArrays
triangles (position.xyz, normal.xyz, uv, AO as little-endian float32).
Carbon draws alone then have a float32 tangent.xyz per vertex in draw order,
followed by emboss draws with a float32 tangent.xyzw (T.xyz, handedness) per
vertex in draw order. Material first/count are in vertices. Texture offsets
are in bytes from the start of the payload, with RGBA8 rows in the archive
decoder's order.
"""

from __future__ import annotations

import json
import math
import struct
import tempfile
from dataclasses import asdict
from itertools import pairwise
from pathlib import Path

import numpy as np

from dsfforza.build import car_compression
from dsfforza.convert import paint
from dsfforza.formats import chnk
from dsfforza.formats.vehicle_mesh import child, payload
from dsfforza.formats.vo3d import VO3D
from dsfforza.game import car_render


def _palette(chunk: Path) -> list[dict]:
    # Same kind-0 NONR / SPSR / SPSS as car_render.paint_colour. Preserve
    # SPSP order (Forza Combo_Colors.Sequence, research/gui-assets.md,
    # "Paint colour"). Only the small NONR subtree needs a second read.
    with chunk.open("rb") as stream:
        root = chnk.read_chunk(stream, 0, depth=0)
        full = car_render._parse_vehc_nonr(stream, root.entries[0])
        palette = paint.palette_set(stream, full)
        entries = []
        for entry in palette.children if palette else ():
            colour = car_render.Paint.entry(paint.spsp_params(stream, entry))
            shading = car_render.SHADING["metallic" if colour.metallic else "paint"]
            entries.append(
                {
                    "paint": asdict(colour),
                    "shading": asdict(shading),
                    "swatch": [round(255 * paint.linear_to_srgb(c)) for c in colour.c2],
                    "stripe": None
                    if colour.stripe is None
                    else [round(255 * paint.linear_to_srgb(c)) for c in colour.stripe],
                }
            )
        return entries


def _driver_eye(upvh: bytes, vo3d: bytes) -> dict:
    from dsfforza.convert.cockpit.displays import DSF_NEAR_BASE, DSF_NEAR_FOV_SCALE
    from dsfforza.convert.cockpit.hierarchy import head_camera

    eye, _ = head_camera(upvh, vo3d)
    v = VO3D.parse(vo3d)
    # Driver.exe 005B6324 and 005B7971. The target Y is absolute. Rotating
    # the camera frame 180 degrees about Y negates both X and Z, then
    # negating the forward vector gives the renderer's backward direction.
    x, y, z = v.get(433), eye[1] - v.get(434), v.get(435)
    hfov = math.radians(v.get(436))
    if not 0 < hfov < math.pi or not math.hypot(x, y, z):
        raise ValueError("Invalid cockpit camera.")
    return {
        "position": eye,
        "yaw": math.atan2(x, z),
        "pitch": math.atan2(y, math.hypot(x, z)),
        "hfov": hfov,
        "near": DSF_NEAR_BASE * DSF_NEAR_FOV_SCALE / hfov,
    }


def _index_drsp_entries(stream, root_entries) -> tuple[dict[bytes, object], dict[bytes, object]]:
    """Index local TEXC and MACO entries in ascending VEHC kind order (2 > 1 > 0)."""
    texc_entries: dict[bytes, object] = {}
    maco_entries: dict[bytes, object] = {}
    for vehc_raw in root_entries[:3]:
        vehc = chnk.parse_entry(stream, vehc_raw, depth=0)
        mdxn = child(vehc, "MDXN", None)
        if mdxn is None:
            continue
        mdxn = car_render._parse_drsp_shallow(stream, mdxn, need_mesh=False)
        for drsp in mdxn.children:
            if drsp.tag != "DRSP":
                continue
            for entry in drsp.children:
                if entry.tag == "TEXC":
                    texc_entries[payload(stream, child(entry, "UIDC"))[:8]] = entry
                elif entry.tag == "MACO":
                    maco_entries[payload(stream, child(entry, "MAHE"))[:8]] = entry
    return texc_entries, maco_entries


def _base_textures(chunk: Path, scene: car_render.Scene) -> dict[int, list[np.ndarray]]:
    """Resolve g_texBase1..6 sheets for multi-base decal/trim materials in `scene`."""
    from dsfforza.convert import decal_shaders as fx
    from dsfforza.convert import dsf_materials as dm

    targets = [(i, m) for i, m in enumerate(scene.materials) if m.uid and (m.decal or m.trim is not None)]
    if not targets:
        return {}
    with chunk.open("rb") as raw, chnk.mapped_view(raw) as stream:
        root = chnk.read_chunk(stream, 0, depth=0)
        texc_entries, maco_entries = _index_drsp_entries(stream, root.entries)
        decoded: dict[bytes, np.ndarray] = {}
        multi: list[tuple[int, car_render.Material, bytes, dict[str, bytes]]] = []
        extra_names = fx.BASE_TEXTURES[1:]
        for idx, mat in targets:
            maco = maco_entries.get(mat.uid)
            if maco is None:
                continue
            maco = car_render._ensure_maco_parsed(stream, maco)
            info = dm.material_info(stream, maco)
            diffuse_uid = next(iter(info["textures"]), None)
            if diffuse_uid is None:
                continue
            if mat.texture is not None:
                decoded.setdefault(diffuse_uid, mat.texture)
            _, _, tex_uids = car_render._marp_params(stream, maco)
            if any(name in tex_uids for name in extra_names):
                multi.append((idx, mat, diffuse_uid, tex_uids))
        result: dict[int, list[np.ndarray]] = {}
        for idx, mat, diffuse_uid, tex_uids in multi:
            slots = [mat.texture]
            for name in extra_names:
                t_uid = tex_uids.get(name, diffuse_uid)
                if t_uid == diffuse_uid:
                    slots.append(mat.texture)
                    continue
                if t_uid not in decoded:
                    te = texc_entries.get(t_uid)
                    decoded[t_uid] = car_render._decode_texture(stream, te) if te is not None else mat.texture
                slots.append(decoded[t_uid])
            while len(slots) > 1 and slots[-1] is mat.texture:
                slots.pop()
            if len(slots) > 1:
                result[idx] = slots
        return result


def _load(vanilla: Path, car_sp: Path, *, cockpit: bool) -> tuple[car_render.Scene, list[dict], dict | None]:
    def load(chunk: Path):
        camera = None
        if cockpit:
            with chunk.open("rb") as stream:
                root = chnk.read_chunk(stream, 0, depth=0)
                full = car_render._parse_vehc_nonr(stream, root.entries[0])
                nonr = child(full, "NONR")
                camera = _driver_eye(payload(stream, child(nonr, "UPVH")), payload(stream, child(nonr, "VO3D")))
        palette = _palette(chunk)
        # Kind 1 alone has the driver-facing shell, glass and instruments.
        # Combining it with kind 2 would duplicate the chase cabin.
        # Load sheet 0 as the base texture so multi-base draws index g_texBase1..6 cleanly.
        scene = car_render.load_scene(
            (vanilla, chunk),
            0,
            entry="interior" if cockpit else "exterior",
            interior=False,
            physical=False,
            base_index=0,
        )
        if any(entry["paint"].get("base_index", 0) for entry in palette):
            base_maps = _base_textures(chunk, scene)
            if base_maps:
                scene.info = {**(scene.info or {}), "base_textures": base_maps}
        return scene, palette, camera

    with car_sp.open("rb") as stream:
        compressed = car_compression.is_compressed(stream.read(4))
    if not compressed:
        return load(car_sp)
    # vehicle_mesh.load reopens the chunk by path. In Pyodide the temporary
    # directory is on MEMFS, independent of the player's read-only mount.
    with tempfile.TemporaryDirectory() as folder:
        chunk = Path(folder) / "car.sp"
        chunk.write_bytes(car_compression.decompress_car_sp(car_sp.read_bytes()))
        return load(chunk)


def _material(mat: car_render.Material) -> dict:
    # _shade_material_slice routes a decal with its own shading to
    # _shade_physical and palette-linked paint to _shade_studio.
    kind = mat.kind
    if mat.decal:
        kind = "metallic" if mat.paint.metallic else "paint"
    elif mat.trim is not None:
        kind = "trim"
    elif mat.optics is not None:
        kind = "lights"
    shading = mat.shading or car_render.SHADING[kind]
    draw = {
        "kind": mat.kind,
        "colour": mat.colour.tolist(),
        "packed": mat.packed,
        "paint": asdict(mat.paint) if mat.paint is not None else None,
        "paletteShading": mat.paint is not None and mat.shading is None,
        "alphaTest": mat.alpha_test,
        "glassTexkill": mat.glass_texkill and mat.texture is not None,
        "texture": None,
        "shading": asdict(shading),
        "trim": asdict(mat.trim) if mat.trim is not None else None,
        "optics": asdict(mat.optics) if mat.optics is not None else None,
        "decal": {
            "program": mat.program,
            "scale": mat.scale,
            "paint_scale": mat.paint_scale,
            "paint_blend": mat.paint_blend,
            "ink_tint": mat.ink_tint,
            "cube_tint": mat.cube_tint,
            "decal_coat": mat.decal_coat,
        }
        if mat.decal
        else None,
    }
    if mat.emboss is not None:
        draw["emboss"] = asdict(mat.emboss)
    return draw


def _draw_ranges(scene: car_render.Scene, order: np.ndarray):
    # Keep the MODL extra=0x7 order used by _peel_modl_ordered, including
    # distinct submodels which share a material but straddle another pass.
    if not len(order):
        return
    indices = scene.mat[order]
    split = indices[1:] != indices[:-1]
    if scene.trans_order is not None:
        layers = scene.trans_order[order]
        split |= layers[1:] != layers[:-1]
    starts = np.r_[0, np.flatnonzero(split) + 1, len(order)]
    for start, end in pairwise(starts):
        mat_idx = int(indices[start])
        layer = int(scene.trans_order[order[start]]) if scene.trans_order is not None else -1
        yield mat_idx, scene.materials[mat_idx], int(end - start), layer


def pack(vanilla: Path, car_sp: Path, *, cockpit: bool = False) -> bytes:
    """Resolve a raw or DSFZ car.sp against the player's vanilla dngvehicles.sp."""
    scene, palette, camera = _load(vanilla, car_sp, cockpit=cockpit)
    order = np.argsort(scene.mat, kind="stable")
    vertices = np.empty((len(order), 3, 9), dtype="<f4")
    vertices[:, :, :3] = scene.pos[order]
    vertices[:, :, 3:6] = scene.nrm[order]
    vertices[:, :, 6:8] = scene.uv[order]
    vertices[:, :, 8] = scene.ao[order]

    materials = []
    first = 0
    offset = vertices.nbytes
    textures: dict[int, dict[str, int]] = {}
    buffers = [vertices]
    if scene.fibre is not None:
        # Match the stable vertex order, omitting the zero-filled directions
        # on ordinary surfaces. load_scene sets weave for trim.mode[3].
        carbon = np.array([m.weave is not None for m in scene.materials])
        carbon_order = order[carbon[scene.mat[order]]]
        if len(carbon_order):
            tangents = np.ascontiguousarray(scene.fibre[carbon_order], dtype="<f4")
            buffers.append(tangents)
            offset += tangents.nbytes
    if scene.tangent is not None:
        # Match the stable vertex order, packing s12 (T.xyz, handedness) only
        # for FORZA_CockpitEmboss_LOD1 draws with a normal map.
        emboss = np.array([m.emboss is not None and m.normal_map is not None for m in scene.materials])
        emboss_order = order[emboss[scene.mat[order]]]
        if len(emboss_order):
            emboss_tangents = np.ascontiguousarray(scene.tangent[emboss_order], dtype="<f4")
            buffers.append(emboss_tangents)
            offset += emboss_tangents.nbytes

    def add_texture(tex: np.ndarray) -> dict[str, int]:
        nonlocal offset
        # load_scene and _base_textures cache each decoded RGBA8 array by texture UID.
        key = id(tex)
        if key not in textures:
            height, width, _ = tex.shape
            textures[key] = {"offset": offset, "width": width, "height": height}
            buffers.append(tex)
            offset += tex.nbytes
        return textures[key]

    base_maps = (scene.info or {}).get("base_textures") or {}
    for mat_idx, mat, triangles, layer in _draw_ranges(scene, order):
        draw = _material(mat)
        if layer >= 0:
            draw["layer"] = layer
        count = 3 * triangles
        draw.update(first=first, count=count)
        first += count
        for name, tex in (
            ("texture", mat.texture),
            ("weave", mat.weave),
            ("normalMap", mat.normal_map if mat.emboss is not None and scene.tangent is not None else None),
        ):
            if tex is not None:
                draw[name] = add_texture(tex)
        sheets = base_maps.get(mat_idx)
        if sheets and len(sheets) > 1:
            draw["baseTextures"] = [add_texture(tex) if tex is not None else None for tex in sheets]
        materials.append(draw)

    header = {
        "bounds": [p.tolist() for p in scene.bounds()],
        "vertexCount": first,
        "materials": materials,
        "palette": palette,
    }
    if camera is not None:
        header["driverEye"] = camera
    data = json.dumps(header, separators=(",", ":"), allow_nan=False).encode()
    data += b" " * (-len(data) % 4)
    # Join the contiguous NumPy buffers directly, avoiding another full
    # payload copy in the worker's wasm heap.
    return b"".join((struct.pack("<I", len(data)), data, *buffers))
