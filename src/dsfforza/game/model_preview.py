"""Pack a garage scene for the Web Builder's local WebGL viewer.

A little-endian u32 gives the byte length of the space-padded UTF-8 JSON
header. The payload starts on the next 4-byte boundary with drawArrays
triangles (position.xyz, normal.xyz, uv, AO as little-endian float32).
Material first/count are in vertices. Texture offsets are in bytes from
the start of the payload, with RGBA8 rows in the archive decoder's order.
"""

from __future__ import annotations

import json
import struct
import tempfile
from dataclasses import asdict
from pathlib import Path

import numpy as np

from dsfforza.build import car_compression
from dsfforza.convert import paint
from dsfforza.formats import chnk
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


def _load(vanilla: Path, car_sp: Path) -> tuple[car_render.Scene, list[dict]]:
    # Like the garage picture, the direct loader reads VEHC kinds 0..2 in
    # order (spool_id unused), ignoring the package's trailing VSCT. Kind 2
    # includes the cabin. load_scene also instances the wheels at rest.
    with car_sp.open("rb") as stream:
        compressed = car_compression.is_compressed(stream.read(4))
    if not compressed:
        return car_render.load_scene((vanilla, car_sp), 0, interior=False, physical=False), _palette(car_sp)
    # vehicle_mesh.load reopens the chunk by path. In Pyodide the temporary
    # directory is on MEMFS, independent of the player's read-only mount.
    with tempfile.TemporaryDirectory() as folder:
        chunk = Path(folder) / "car.sp"
        chunk.write_bytes(car_compression.decompress_car_sp(car_sp.read_bytes()))
        return car_render.load_scene((vanilla, chunk), 0, interior=False, physical=False), _palette(chunk)


def _material(mat: car_render.Material) -> dict:
    # _shade_material_slice uses a decal's own Shading when supplied,
    # otherwise _shade_studio uses the underlying palette's paint class.
    # Trim and lamp optics have dedicated shaders. Keep their parameters
    # alongside the generic studio response for their material class.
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


def pack(vanilla: Path, car_sp: Path) -> bytes:
    """Resolve a raw or DSFZ car.sp against the player's vanilla dngvehicles.sp."""
    scene, palette = _load(vanilla, car_sp)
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
    for index, triangles in enumerate(np.bincount(scene.mat)):
        if not triangles:
            continue
        mat = scene.materials[index]
        draw = _material(mat)
        count = 3 * int(triangles)
        draw.update(first=first, count=count)
        first += count
        tex = mat.texture
        if tex is not None:
            # load_scene caches each decoded RGBA8 array by texture UID.
            if id(tex) not in textures:
                height, width, _ = tex.shape
                textures[id(tex)] = {"offset": offset, "width": width, "height": height}
                buffers.append(tex)
                offset += tex.nbytes
            draw["texture"] = textures[id(tex)]
        materials.append(draw)

    header = {
        "bounds": [p.tolist() for p in scene.bounds()],
        "vertexCount": first,
        "materials": materials,
        "palette": palette,
    }
    data = json.dumps(header, separators=(",", ":"), allow_nan=False).encode()
    data += b" " * (-len(data) % 4)
    # Join the contiguous NumPy buffers directly, avoiding another full
    # payload copy in the worker's wasm heap.
    return b"".join((struct.pack("<I", len(data)), data, *buffers))
