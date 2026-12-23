"""Stock FH4 exterior linings. See research/fh4-views.md."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import batched

import numpy as np

from dsfforza.convert import paint

# simplediffuse.shaderbin CBMP, PC CarLightScenario CB0[0].xyz
DIFFUSE = 0x57C321A6
PREFIX = {"fenders": "fenders_a_lod", "platform": "body_a_lod", "bumperr": "bumperr_a_lod", "bumperf": "bumperf_a_lod"}
BUMPER_ROLES = {"BumperF": 35, "BumperR": 36}  # UPVH part roles, see damage/core.py
FRONT_STRUCTURE = 37  # UPVH body roles, see damage/core.py
CHASSIS = 38
RETURN_MATERIALS = {"body_fh4", "dsf_trim_art"}


@dataclass
class Backing:
    lod: int
    positions: np.ndarray
    normals: np.ndarray
    triangles: np.ndarray
    colour: tuple
    contacts: list  # (original subsection, triangle) in this attachment
    required_role: int | None = None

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


def _contacts(body, subs, lod, pieces, *, keep_open):
    allowed = {"body_fh4", "dsf_trim_art", "chrome"}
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
            if other:
                hits.extend(other)
            elif keep_open:
                hits.append(None)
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


def _source_edges(model, meshes, lod, wanted):
    """Include omitted draws and other sections of this attachment."""
    from dsfforza.convert import fh4

    endpoints = {p for edge in wanted for p in edge}
    for mesh, part, mat, lods, _ in meshes:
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
                    yield edge, part, mat


def _platform_trim(model, meshes, lod, pieces, contacts, painted):
    groups = list(_closed_trim(pieces, contacts, painted))
    if not groups:
        return
    needed = {i for group, anchors in groups for i in (*group, *anchors)}
    wanted = {e for i in needed for e in pieces[i][1]}
    wanted |= {(b, a) for a, b in wanted}
    counts = Counter(edge for edge, _, _ in _source_edges(model, meshes, lod, wanted))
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


def _return_groups(pieces, contacts, *, both_per_piece):
    """Close whole groups across split edges of one lining draw."""
    from dsfforza.convert.damage.parts import part_components

    seams = {}
    for i, hits in contacts.items():
        materials = {hit[0].material for hit in hits if hit}
        if not materials or not materials <= RETURN_MATERIALS:
            continue
        if both_per_piece and materials != RETURN_MATERIALS:
            continue
        seams[i] = [e for e, hit in zip(pieces[i][1], hits, strict=True) if hit is None]

    # Connect across a whole edge, then check direction and multiplicity
    # before accepting any member. A free or repeated edge vetoes the group.
    keys = [[frozenset(edge) for edge in edges] for edges in seams.values()]
    groups = defaultdict(list)
    for i, group in zip(seams, part_components(keys), strict=True):
        groups[group].append(i)
    # Keep the draw order of closed pieces and previously supported pairs.
    for group in sorted(groups.values(), key=lambda members: members[-1]):
        if {hit[0].material for i in group for hit in contacts[i] if hit} != RETURN_MATERIALS:
            continue
        counts = Counter(edge for i in group for edge in seams[i])
        if all(n == 1 and counts[b, a] == 1 for (a, b), n in counts.items()):
            yield group


def _anchored_islands(edges, anchors, required=None):
    """A shared index at a point cannot supply another island's contacts."""
    from dsfforza.convert.damage.parts import part_components

    # Keep the original index component intact. Test every region connected
    # by full source edges independently (Focus RS mask 8).
    # A hard split within a piece can duplicate the indices of a whole edge.
    triangles = list(batched(edges, 3, strict=True))
    keys = [[frozenset(edge) for edge in tri] for tri in triangles]
    materials = defaultdict(set)
    for tri, group in zip(triangles, part_components(keys), strict=True):
        votes = materials[group]
        for edge in tri:
            if edge in anchors:
                votes.add(anchors[edge])
    return all(votes == required if required else bool(votes) for votes in materials.values())


def _return_source(kind, model, meshes, lod, wanted):
    from dsfforza.convert import fh4

    counts = Counter()
    source = {}
    attachment = kind.casefold()
    section = fh4.PANELS.get(attachment, "body")
    for edge, part, mat in _source_edges(model, meshes, lod, wanted):
        counts[edge] += 1
        if fh4.section_name(kind, part) != section:
            continue
        # Keep the authored material as well as its packed technique.
        # Frame and undercarriage are distinct edges of a fender return.
        name = mat.name.casefold()
        if part == attachment and name == "frame":
            source[edge] = ("dsf_trim_art", "frame")
        elif part == attachment == "fenders" and name in {"undercarriage", "undercarriage_001"}:
            source[edge] = ("dsf_trim_art", "undercarriage")
        elif part == attachment == "bumperf" and name == "rubbertrim":
            # The front wheel opening can end at a rubber strip. It votes
            # for the owner but cannot stand in for frame or paint.
            source[edge] = ("dsf_trim_art", None)
        elif fh4.role(kind, part, mat) == "body_fh4":
            # The painted bumper may share a draw with its embossing.
            source[edge] = ("body_fh4", "paint")
    return counts, source


def _closed_returns(kind, model, meshes, lod, xyz, pieces, contacts, painted):
    """Close the whole return before adding any still missing pieces."""
    rear = kind == "BumperR"
    required = {"paint", "frame"}
    if kind.casefold() == "fenders":
        required.add("undercarriage")
    groups = list(_return_groups(pieces, contacts, both_per_piece=rear))
    if not groups:
        return
    # Check every split and internal edge. An extra incidence anywhere
    # vetoes the entire group.
    edges = {
        i: [edge for tri in xyz[pieces[i][0]].tolist() for edge in _edges(tuple(map(tuple, tri)))]
        for group in groups
        for i in group
    }
    wanted = {e for values in edges.values() for e in values}
    wanted |= {(b, a) for a, b in wanted}
    counts, source = _return_source(kind, model, meshes, lod, wanted)
    for group in groups:
        if any(counts[a, b] != 1 or counts[b, a] != 1 for i in group for a, b in edges[i]):
            continue
        # Only the verified seams lack contacts. Source incidence above
        # guarantees that each directed boundary edge occurs exactly once.
        boundary = {
            edge: hit for i in group for edge, hit in zip(pieces[i][1], contacts[i], strict=True) if hit is not None
        }
        if not all((b, a) in source and source[b, a][0] == sub.material for (a, b), (sub, _) in boundary.items()):
            continue
        # Every island has direct skin contacts. Front returns can split
        # across materials, so check their full perimeter again after joining.
        anchors = {e: name for e in boundary if (name := source[e[::-1]][1])}
        if not all(_anchored_islands(edges[i], anchors, required if rear else None) for i in group):
            continue
        if not rear and not _anchored_islands([e for i in group for e in edges[i]], anchors, required):
            continue
        # Existing paint-only pieces still vote on the owner. Never draw them twice.
        yield np.vstack([pieces[i][0] for i in group if i not in painted]), list(boundary.values())


def bumper_panel(panels, role):
    """Require a single bumper with its own transform and detached part."""
    matches = [p for p in panels.values() if p.role == role]
    if len(matches) != 1:
        return None
    panel = matches[0]
    if panel.part is None or panel.part <= 0 or len(panel.records) != 1:
        return None
    r = panel.record
    if r.hinge < 0 or r.body < 0 or r.slot <= 0 or r.model <= 0 or (r.slot, r.model) != panel.pair:
        return None
    for other in panels.values():
        if other is panel:
            continue
        # host_panels groups by s9 pair. Panel.role only describes the first record.
        if any(record.role == role for record in other.records[1:]):
            return None
        if other.part == panel.part or other.pair[0] == r.slot or other.pair[1] == r.model:
            return None
    return panel.pair


def collect(kind, model, mask, body, first):
    prefix = PREFIX.get(kind.casefold())
    if body is None or not prefix or not hasattr(model, "backing_flags"):
        return

    from dsfforza.convert import fh4

    kind = fh4.part_type(kind)
    platform = kind.casefold() == "platform"
    bumper = kind in BUMPER_ROLES
    if body.name != fh4.PANELS.get(kind.casefold(), "body"):
        return
    meshes = list(fh4.selected_meshes(kind, model, mask, set()))
    if any(
        mesh.skinning_elements_count
        or not 0 <= mesh.bone_index < len(model.skeleton.bones)
        or model.skeleton.bones[mesh.bone_index].name != "root"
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
            contacts = dict(_contacts(body, body.subsections[first:], lod, pieces, keep_open=not platform))
            painted = set()
            if not bumper:
                for i, hits in contacts.items():
                    direct = [hit for hit in hits if hit]
                    materials = {sub.material for sub, _ in direct}
                    if materials == {"body_fh4"} or (platform and "body_fh4" in materials):
                        painted.add(i)
                        yield Backing(lod, xyz, normals, pieces[i][0], colour, direct, CHASSIS if platform else None)
            if platform:
                for tris, hits in _platform_trim(model, meshes, lod, pieces, contacts, painted):
                    yield Backing(lod, xyz, normals, tris, colour, hits, CHASSIS)
            else:
                role = BUMPER_ROLES.get(kind, FRONT_STRUCTURE)
                for tris, hits in _closed_returns(kind, model, meshes, lod, xyz, pieces, contacts, painted):
                    yield Backing(lod, xyz, normals, tris, colour, hits, role)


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
        role = roles[pair]
        if piece.required_role is not None and piece.required_role != role:
            continue
        if piece.required_role is None and role in BUMPER_ROLES.values():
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
