"""Textured DSF materials for converted Forza cars: chassis atlas, TEXC, MACO."""

from __future__ import annotations

import argparse
from pathlib import Path

from dsfforza.convert.dsf_materials.marp import material_info
from dsfforza.convert.dsf_materials.texturing import Texturing
from dsfforza.formats.chnk import child
from dsfforza.formats.dds import DEFAULT_MIPS, dds_file, dds_size, decode_dds
from dsfforza.formats.vehicle_mesh import payload

# --- textured preview ---------------------------------------------------------------

FLAT = {  # shared materials (forza2dsf constants), preview colours
    "001283358afd1027": (150, 24, 28),  # paint
    "001283369afd1027": (90, 110, 130),  # glass
    "0012833b12fe1027": (40, 40, 44),  # trim
    "00128337b2fd1027": (22, 22, 22),  # tyre
}


VIEWS = {"side": (2, 1, 0, 1, 1), "top": (0, 2, 1, -1, 1), "front": (0, 1, 2, 1, 1), "rear": (0, 1, 2, -1, -1)}


def preview(
    archive: Path,
    vehc_index: int,
    png: Path,
    mask: int | None = None,
    size: int = 400,
    views: tuple[str, ...] = ("side", "top", "front", "rear"),
) -> dict:
    """Render side, top, front and rear views of one VEHC with its local
    materials textured (nearest texel of the top mip; textures are looked up
    by UID across the whole archive) and shared materials flat-coloured."""
    from dsfforza.formats import vehicle_mesh as vm
    from dsfforza.formats.chnk import read_chunk

    _, mesh = vm.load(archive, vehc_index)
    textures, materials = {}, {}
    with archive.open("rb") as stream:
        root = read_chunk(stream, 0)
        wanted = {vehc_index} | {
            i
            for i in range(max(0, vehc_index - 2), min(len(root.entries), vehc_index + 3))
            if root.entries[i].tag == "VEHC"
        }
        for i in wanted:
            drsp = child(child(root.entries[i], "MDXN"), "DRSP")
            for e in drsp.children:
                if e.tag == "TEXC":
                    textures[payload(stream, child(e, "UIDC"))[:8]] = decode_dds(payload(stream, child(e, "DXTC")))
                elif e.tag == "MACO":
                    info = material_info(stream, e)
                    materials[info["uid"]] = info
    subs = vm.lod_submodels(mesh, mask) if mask is not None else mesh.submodels
    stats = {"textured_triangles": 0, "flat_triangles": 0, "missing_texture": 0}
    tris = []
    for sub in subs:
        info = materials.get(sub.material)
        tex = None
        if info and info["textures"]:
            tex = textures.get(next(iter(info["textures"])))
            if tex is None:
                stats["missing_texture"] += 1
        flat = FLAT.get(sub.material.hex(), (200, 0, 200))
        for vb, tri in vm.triangles(mesh, sub):
            uv_el = vb.element(8)
            pts = [vm.position(vb, i) for i in tri]
            uvs = [vb.read(uv_el, i)[:2] for i in tri] if tex else None
            tris.append((pts, uvs, tex, flat))
            stats["textured_triangles" if tex else "flat_triangles"] += 1
    _render(tris, png, size, [VIEWS[v] for v in views])
    return stats


def _render(tris, path: Path, size: int, views: list) -> None:
    from dsfforza.formats import vehicle_mesh as vm

    ortho_views = [(h, flip, v, d, sign) for h, v, d, sign, flip in views]

    def shader(item, ndl: float):
        shade = 0.35 + 0.65 * ndl
        _pts3, uvs, tex, flat = item
        if not tex:
            return bytes(min(255, int(c * shade)) for c in flat)
        tw, th, trgba = tex

        def pixel(w0: float, w1: float, w2: float) -> bytes:
            u = w0 * uvs[0][0] + w1 * uvs[1][0] + w2 * uvs[2][0]
            t = w0 * uvs[0][1] + w1 * uvs[1][1] + w2 * uvs[2][1]
            o = ((min(th - 1, max(0, int(t * th)))) * tw + min(tw - 1, max(0, int(u * tw)))) * 4
            return bytes(min(255, int(c * shade)) for c in trgba[o : o + 3])

        return pixel

    vm.render_orthographic(tris, ortho_views, path, size, shader)


# --- CLI ---------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("atlas", help="build a car's DSF chassis atlas")
    a.add_argument("car", type=Path)
    a.add_argument("--carbin")
    a.add_argument("--lods", default="1,2,3,4,5")
    a.add_argument("--size", default="512x512")
    a.add_argument("--mips", type=int, default=DEFAULT_MIPS)
    a.add_argument("--png", type=Path, help="RGB preview")
    a.add_argument("--dds", type=Path)
    p = sub.add_parser("preview", help="render a VEHC entry with its textures")
    p.add_argument("archive", type=Path)
    p.add_argument("vehc", type=int)
    p.add_argument("--lod", type=int, help="MODL mask (4, 8, 16, 1, 2, 64)")
    p.add_argument("--png", type=Path, required=True)
    p.add_argument("--size", type=int, default=400)
    p.add_argument("--views", default="side,top,front,rear")
    args = parser.parse_args(argv)

    if args.cmd == "atlas":
        from dsfforza.formats import carbin

        sections = carbin.parse((args.car / (args.carbin or f"{args.car.name}.carbin")).read_bytes())
        w, h = (int(x) for x in args.size.split("x"))
        t = Texturing(args.car, size=(w, h), mips=args.mips)
        t.plan(sections, {int(x) for x in args.lods.split(",")})
        print(t.summary())
        rgba = t.render()
        if args.png:
            from dsfforza.formats import xds

            opaque = bytearray(rgba)
            opaque[3::4] = b"\xff" * (w * h)
            xds.write_png(args.png, w, h, opaque)
        if args.dds:
            args.dds.write_bytes(dds_file(rgba, w, h, args.mips))
            print(f"wrote {args.dds} ({dds_size(w, h, args.mips):#x} bytes)")
    else:
        stats = preview(args.archive, args.vehc, args.png, args.lod, args.size, tuple(args.views.split(",")))
        print(stats)
