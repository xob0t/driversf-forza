"""Pack a garage or driver-eye scene for the Web Builder's local WebGL viewer.

A little-endian u32 gives the byte length of the space-padded UTF-8 JSON
header. The payload starts on the next 4-byte boundary with drawArrays
triangles (position.xyz, normal.xyz, uv, AO as little-endian float32).
Carbon draws alone then have a float32 tangent.xyz per vertex in draw order.
Material first/count are in vertices. Texture offsets are in bytes from
the start of the payload, with RGBA8 rows in the archive decoder's order.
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


def _load(vanilla: Path, car_sp: Path, *, cockpit: bool) -> tuple[car_render.Scene, list[dict], dict | None]:
    def load(chunk: Path):
        camera = None
        if cockpit:
            with chunk.open("rb") as stream:
                root = chnk.read_chunk(stream, 0, depth=0)
                full = car_render._parse_vehc_nonr(stream, root.entries[0])
                nonr = child(full, "NONR")
                camera = _driver_eye(payload(stream, child(nonr, "UPVH")), payload(stream, child(nonr, "VO3D")))
        # Kind 1 alone has the driver-facing shell, glass and instruments.
        # Combining it with kind 2 would duplicate the chase cabin.
        scene = car_render.load_scene(
            (vanilla, chunk), 0, entry="interior" if cockpit else "exterior", interior=False, physical=False
        )
        return scene, _palette(chunk), camera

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
    return {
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
        layer = int(scene.trans_order[order[start]]) if scene.trans_order is not None else -1
        yield scene.materials[indices[start]], int(end - start), layer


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
    textures = {}
    buffers = [vertices]
    if scene.fibre is not None:
        # Match the stable vertex order, omitting the zero-filled directions
        # on ordinary surfaces. load_scene sets weave for trim.mode[3].
        carbon = np.array([m.weave is not None for m in scene.materials])
        carbon_order = order[carbon[scene.mat[order]]]
        tangents = np.ascontiguousarray(scene.fibre[carbon_order], dtype="<f4")
        buffers.append(tangents)
        offset += tangents.nbytes
    for mat, triangles, layer in _draw_ranges(scene, order):
        draw = _material(mat)
        if layer >= 0:
            draw["layer"] = layer
        count = 3 * triangles
        draw.update(first=first, count=count)
        first += count
        for name, tex in (("texture", mat.texture), ("weave", mat.weave)):
            if tex is None:
                continue
            # load_scene caches each decoded RGBA8 array by texture UID.
            if id(tex) not in textures:
                height, width, _ = tex.shape
                textures[id(tex)] = {"offset": offset, "width": width, "height": height}
                buffers.append(tex)
                offset += tex.nbytes
            draw[name] = textures[id(tex)]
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
