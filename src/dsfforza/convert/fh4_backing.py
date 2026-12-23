"""Stock FH4 exterior linings. See research/fh4-views.md, Fender and Platform backing."""

from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from dsfforza.convert import paint

# simplediffuse.shaderbin CBMP, PC CarLightScenario CB0[0].xyz
DIFFUSE = 0x57C321A6
PREFIX = {"fenders": "fenders_a_lod", "platform": "body_a_lod"}


@dataclass
class Backing:
    lod: int
    positions: np.ndarray
    normals: np.ndarray
    triangles: np.ndarray
    colour: tuple
    contacts: list  # (original body subsection, triangle) in this attachment
    chassis_only: bool

    def owner(self, assign):
        owners = {assign.get((id(sub), k)) for sub, k in self.contacts}
        return owners.pop() if len(owners) == 1 else None


def _edges(triangle):
    a, b, c = triangle
    return (a, b), (b, c), (c, a)


def _pieces(xyz, indices):
    """Keep the authored vertex splits even where positions coincide."""
    from dsfforza.convert.damage.parts import part_components

    triangles = indices.reshape(-1, 3).tolist()
    groups = defaultdict(list)
    for group, tri in zip(part_components(triangles), triangles, strict=True):
        groups[group].append(tri)
    points = list(map(tuple, xyz.tolist()))
    for tris in groups.values():
        edges = [(points[a], points[b]) for tri in tris for a, b in _edges(tri)]
        unique = set(edges)
        if len(unique) == len(edges) and all(a != b for a, b in edges):
            yield np.asarray(tris), [(a, b) for a, b in edges if (b, a) not in unique]


def _contacts(body, subs, lod, pieces, *, platform):
    # Platform paint returns also meet underbody trim and chrome strips.
    # Keep those contacts in the ownership vote, never as a sole anchor.
    allowed = {"body_fh4", "dsf_trim_art", "chrome"} if platform else {"body_fh4"}
    wanted = {(a, b) for _, edges in pieces for a, b in edges}
    wanted |= {(b, a) for a, b in wanted}
    links = defaultdict(list)
    pool = body.lod_vertices
    for sub in subs:
        if sub.lod != lod:
            continue
        for k, tri in enumerate(sub.tri_array().tolist()):
            for i, j in _edges(tri):
                edge = pool[i].position, pool[j].position
                if edge in wanted:
                    links[edge].append((sub, k))
    for tris, edges in pieces:
        hits = []
        for a, b in edges:
            other = links.get((b, a), ())
            if (a, b) in links or len(other) > 1 or (other and other[0][0].material not in allowed):
                break
            hits.extend(other)
        else:
            if any(sub.material == "body_fh4" for sub, _ in hits):
                yield tris, hits


def collect(kind, model, mask, body, first):
    prefix = PREFIX.get(kind.casefold())
    if body is None or not prefix or not hasattr(model, "backing_flags"):
        return

    from dsfforza.convert import fh4

    platform = kind.casefold() == "platform"
    meshes = list(fh4.selected_meshes(kind, model, mask, set()))
    if any(
        mesh.skinning_elements_count or model.skeleton.bones[mesh.bone_index].name != "root"
        for mesh, _, _, lods, _ in meshes
        if lods
    ):
        return
    for mesh, _, mat, lods, _ in meshes:
        if (
            not lods
            or mesh.render_pass != 0x11
            or not mesh.name.lower().startswith(prefix)
            or "|" in mesh.name
            or mat.name.casefold() != "backfacinggeo"
            or model.backing_flags.get(mat.name) != 0
            or mat.params.shader_name != "simplediffuse"
        ):
            continue
        param = mat.params.parameters.get(DIFFUSE)
        if param is None or param.type != 1:
            continue
        colour = tuple(round(paint.linear_to_srgb(x) * 255) for x in param.value[:3])
        xyz, normals, _, indices = fh4.decode(model, mesh)
        pieces = list(_pieces(xyz, indices))
        for lod in lods:
            for tris, contacts in _contacts(body, body.subsections[first:], lod, pieces, platform=platform):
                yield Backing(lod, xyz, normals, tris, colour, contacts, chassis_only=platform)


def draw(backing, lod, sections, assign, builder, place, textures, roles):
    """Append only after assignment. Use the existing atlas and original AO occluders."""
    from dsfforza.convert import dsf_materials, forza_materials
    from dsfforza.convert.forza2dsf import vertices

    atlas = textures.texturing
    material = textures.installed.materials.get(dsf_materials.CHASSIS)
    if material is None:
        return
    groups = defaultdict(list)
    for piece in backing:
        if piece.lod != lod or (pair := piece.owner(assign)) not in roles:
            continue
        if piece.chassis_only and roles[pair] != 38:  # UPVH chassis, see damage/core.py
            continue
        # Same colour conversion as dsf_trim_art, without repacking the
        # atlas or allocating space for pieces that may have no owner.
        key = ("swatch", *atlas._convert_texel(forza_materials.NODAMAGE, *piece.colour, 255))
        if key in atlas.solids:
            groups[pair].append((piece, atlas.solid_uv(key)))
    if not groups:
        return

    occluders = vertices.body_occluder_triangles(sections)
    for pair, pieces in groups.items():
        positions, normals, uv, indices = [], [], [], []
        for piece, cell in pieces:
            used, flat = np.unique(piece.triangles.ravel(), return_inverse=True)
            indices.extend((flat + len(uv)).tolist())
            positions.append(piece.positions[used])
            normals.append(piece.normals[used])
            uv.extend([cell] * len(used))
        xyz, nrm = np.vstack(positions), np.vstack(normals)
        sky = vertices.body_sky(xyz, nrm, occluders)
        raw = vertices.encode_vertices_batch(
            builder.layout[material][0],
            place.points_array(xyz),
            uv,
            uv,
            nrm * (-1, 1, -1),
            [vertices.RIGID] * len(uv),
            sky,
        )
        yield pair, builder.add_flat(material, raw, indices)
