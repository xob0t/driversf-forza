"""Stock FH4 exterior linings. See research/fh4-views.md, Fender and Platform backing."""

from collections import Counter, defaultdict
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
    # Keep every contact in the ownership vote. A trim-only piece needs
    # the additional source checks in _platform_trim.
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
    for i, (_, edges) in enumerate(pieces):
        hits = []
        for a, b in edges:
            other = links.get((b, a), ())
            if (a, b) in links or len(other) > 1 or (other and other[0][0].material not in allowed):
                break
            hits.extend(other)
        else:
            if hits:
                yield i, hits


def _closed_trim(pieces, contacts, painted):
    """Each index component needs its own trim and painted-return contacts.
    Test adjacent trim pieces together so an unowned seam vetoes both."""
    from dsfforza.convert.damage.parts import part_components

    trim = [i for i in contacts if i not in painted]
    if not trim:
        return
    neighbours = {edge: i for i, (_, edges) in enumerate(pieces) for edge in edges}
    # Only share a vote along a whole edge, never at a common point.
    keys = [[frozenset(edge) for edge in pieces[i][1]] for i in trim]
    groups = defaultdict(list)
    for i, group in zip(trim, part_components(keys), strict=True):
        groups[group].append(i)
    for group in groups.values():
        anchors = set()
        for i in group:
            edges = pieces[i][1]
            adjacent = [neighbours[b, a] for a, b in edges if (b, a) in neighbours]
            returns = painted.intersection(adjacent)
            if not returns or len(edges) != len(contacts[i]) + len(adjacent) or set(adjacent).difference(contacts):
                break
            anchors.update(returns)
        else:
            yield group, anchors


def _source_counts(model, meshes, lod, wanted):
    """Include omitted draws and other sections of this attachment."""
    from dsfforza.convert import fh4

    endpoints = {p for edge in wanted for p in edge}
    counts = Counter()
    for mesh, _, _, lods, _ in meshes:
        if lod not in lods:
            continue
        xyz, _, _, indices = fh4.decode(model, mesh)
        points = list(map(tuple, xyz.tolist()))
        tris = indices.reshape(-1, 3)
        on_border = np.array([p in endpoints for p in points], dtype=bool)
        for tri in tris[on_border[tris].sum(axis=1) >= 2].tolist():
            for a, b in _edges(tri):
                edge = points[a], points[b]
                if edge in wanted:
                    counts[edge] += 1
    return counts


def _platform_trim(model, meshes, lod, pieces, contacts, painted):
    groups = list(_closed_trim(pieces, contacts, painted))
    if not groups:
        return
    needed = {i for group, anchors in groups for i in (*group, *anchors)}
    wanted = {e for i in needed for e in pieces[i][1]}
    counts = _source_counts(model, meshes, lod, wanted | {(b, a) for a, b in wanted})
    borders = {e for _, edges in pieces for e in edges}
    valid = set()
    for i in needed:
        edges = pieces[i][1]
        # A paint return can have free edges. No extra face may meet
        # even those edges if we use the return as a trim anchor.
        if any(counts[a, b] != 1 or counts[b, a] > 1 for a, b in edges):
            continue
        expected = len(contacts[i]) + sum((b, a) in borders for a, b in edges)
        if sum(counts[b, a] for a, b in edges) == expected:
            valid.add(i)
    for group, anchors in groups:
        if not valid.issuperset((*group, *anchors)):
            continue
        # All original trim and paint neighbours must vote for the same
        # chassis panel. Keep the split vertices and the original winding.
        hits = [hit for i in (*group, *anchors) for hit in contacts[i]]
        yield np.vstack([pieces[i][0] for i in group]), hits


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
            contacts = dict(_contacts(body, body.subsections[first:], lod, pieces, platform=platform))
            painted = set()
            for i, hits in contacts.items():
                if any(sub.material == "body_fh4" for sub, _ in hits):
                    painted.add(i)
                    yield Backing(lod, xyz, normals, pieces[i][0], colour, hits, chassis_only=platform)
            if platform:
                for tris, hits in _platform_trim(model, meshes, lod, pieces, contacts, painted):
                    yield Backing(lod, xyz, normals, tris, colour, hits, chassis_only=True)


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
