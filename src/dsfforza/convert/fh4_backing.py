"""Stock FH4 exterior linings. See research/fh4-views.md."""

import re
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
INNER_BACKING_SECTION = "front_struct_fh4"
RADIATOR_TOKENS = ("radiator", "innercooler", "intercooler")
_ID_PREFIX_RE = re.compile(r"^id\d+_", re.IGNORECASE)


def _strip_id_prefix(name: str) -> str:
    return _ID_PREFIX_RE.sub("", name)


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
        """Require one original (slot, model) pair, including paint already drawn.

        DamagePlan.bound can give the wings, chassis and front structure the
        same slot. Their crush targets can still differ (fh4-views.md, #966).
        """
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


def _iter_section_subs(body, subs, extra=()):
    """Yield `(lod_vertices, sub)` over `body`'s slice and any extra `(section, start)` slices."""
    yield from ((body.lod_vertices, sub) for sub in subs)
    for sec, start in extra:
        if sec is not None:
            yield from ((sec.lod_vertices, sub) for sub in sec.subsections[start:])


def _contacts(body, subs, lod, pieces, extra=()):
    allowed = {"body_fh4", "dsf_trim_art", "chrome"}
    wanted = {(a, b) for _, edges in pieces for a, b in edges}
    wanted |= {(b, a) for a, b in wanted}
    links = defaultdict(list)
    for pool, sub in _iter_section_subs(body, subs, extra):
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
            hits.append(other[0] if other else None)
        else:
            if hits:
                yield i, hits


def _closed_trim(pieces, contacts, painted):
    """Build watertight seam-connected groups over all non-painted components
    (including 0-contact seam-only bridges and multi-hop chains) anchored to at
    least one painted return along whole reversed edges."""
    from dsfforza.convert.damage.parts import part_components

    trim = [i for i in contacts if i not in painted]
    if not trim:
        return
    seams = {i: [e for e, hit in zip(pieces[i][1], contacts[i], strict=True) if hit is None] for i in trim}
    painted_open = Counter()
    painted_owner = {}
    for i in painted:
        for e, hit in zip(pieces[i][1], contacts[i], strict=True):
            if hit is None:
                painted_open[e] += 1
                painted_owner[e] = i

    # Only share a vote along a whole edge, never at a common point.
    keys = [[frozenset(edge) for edge in seams[i]] for i in trim]
    groups = defaultdict(list)
    for i, group in zip(trim, part_components(keys), strict=True):
        groups[group].append(i)
    for group in groups.values():
        counts = Counter(e for i in group for e in seams[i])
        anchors = set()
        for (a, b), n in counts.items():
            if n != 1:
                break
            if counts[b, a] == 1 and not painted_open[b, a]:
                continue
            if counts[b, a] == 0 and painted_open[b, a] == 1:
                anchors.add(painted_owner[b, a])
            else:
                break
        else:
            if anchors:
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
                    yield edge, part, mat, mesh.render_pass


def _platform_trim(model, meshes, lod, xyz, pieces, contacts, painted):
    groups = list(_closed_trim(pieces, contacts, painted))
    if not groups:
        return
    needed = {i for group, anchors in groups for i in (*group, *anchors)}
    group_pieces = {i for group, _ in groups for i in group}
    all_edges = {
        i: [edge for tri in xyz[pieces[i][0]].tolist() for edge in _edges(tuple(map(tuple, tri)))] for i in group_pieces
    }
    wanted = {e for i in needed for e in pieces[i][1]} | {e for es in all_edges.values() for e in es}
    wanted |= {(b, a) for a, b in wanted}
    counts = Counter(edge for edge, _, _, _ in _source_edges(model, meshes, lod, wanted))
    borders = {e for _, edges in pieces for e in edges}
    valid = set()
    for i in needed:
        if i in group_pieces:
            if all(counts[a, b] == 1 and counts[b, a] == 1 for a, b in all_edges[i]):
                valid.add(i)
            continue
        edges = pieces[i][1]
        # A paint return can have free edges. No extra face may meet
        # even those edges if we use the return as a trim anchor.
        if any(counts[a, b] != 1 or counts[b, a] > 1 for a, b in edges):
            continue
        direct = sum(hit is not None for hit in contacts[i])
        expected = direct + sum((b, a) in borders for a, b in edges)
        if sum(counts[b, a] for a, b in edges) == expected:
            valid.add(i)
    for group, anchors in groups:
        if not valid.issuperset((*group, *anchors)):
            continue
        # All original trim and paint neighbours must vote for the same
        # chassis panel. Keep the split vertices and the original winding.
        hits = [hit for i in (*group, *anchors) for hit in contacts[i] if hit is not None]
        yield np.vstack([pieces[i][0] for i in group]), hits


def _attachment_unpaired(model, meshes, lod):
    """Count all directed edges across selected meshes of this attachment at lod
    and return unpaired adjacency (counts[u, v] == 1 and counts[v, u] == 0)."""
    from dsfforza.convert import fh4

    counts = Counter()
    for mesh, _, _, lods, _ in meshes:
        if lod not in lods:
            continue
        xyz, _, _, indices = fh4.decode(model, mesh)
        points = list(map(tuple, xyz.tolist()))
        for tri in indices.reshape(-1, 3).tolist():
            for a, b in _edges(tri):
                counts[points[a], points[b]] += 1
    out_edges = defaultdict(list)
    in_edges = defaultdict(list)
    for (u, v), n in counts.items():
        if n == 1 and counts[v, u] == 0:
            out_edges[u].append(v)
            in_edges[v].append(u)
    return counts, out_edges, in_edges


def _t_junction_bridges(kind, model, meshes, body, first, lod, pieces, contacts, extra=()):
    """Resolve unpaired backing edges (a, b) with a unique 2-hop unpaired skin path
    (b -> mid -> a) where unpaired_deg(mid) == (1, 1)."""
    open_edges = {e for i, hits in contacts.items() for e, hit in zip(pieces[i][1], hits, strict=True) if hit is None}
    candidates = {(a, b) for a, b in open_edges if (b, a) not in open_edges}
    if not candidates:
        return {}
    all_counts, out_edges, in_edges = _attachment_unpaired(model, meshes, lod)
    raw = {}
    for a, b in candidates:
        if all_counts[a, b] != 1 or all_counts[b, a] != 0:
            continue
        mids = [
            mid
            for mid in out_edges.get(b, ())
            if a in out_edges.get(mid, ()) and len(in_edges[mid]) == 1 and len(out_edges[mid]) == 1
        ]
        if len(mids) == 1:
            raw[a, b] = mids[0]
    if not raw:
        return {}

    needed = {edge for (a, b), mid in raw.items() for edge in ((b, mid), (mid, a))}
    links = defaultdict(list)
    for pool, sub in _iter_section_subs(body, body.subsections[first:], extra):
        if sub.lod != lod:
            continue
        for k, tri in enumerate(sub.tri_array().tolist()):
            for u, v in _edges(tri):
                edge = pool[u].position, pool[v].position
                if edge in needed:
                    links[edge].append((sub, k))
    _, source = _return_source(kind, model, meshes, lod, needed | {(v, u) for u, v in needed})
    bridges = {}
    for (a, b), mid in raw.items():
        e1, e2 = (b, mid), (mid, a)
        h1, h2 = links.get(e1, ()), links.get(e2, ())
        s1, s2 = source.get(e1), source.get(e2)
        if (
            len(h1) == 1
            and len(h2) == 1
            and s1
            and s2
            and s1[0] == h1[0][0].material in RETURN_MATERIALS
            and s2[0] == h2[0][0].material in RETURN_MATERIALS
        ):
            bridges[a, b] = (h1[0], h2[0], s1, s2)
    return bridges


def _return_groups(pieces, contacts, bridges=None):
    """Close whole groups across split edges of one lining draw."""
    from dsfforza.convert.damage.parts import part_components

    bridges = bridges or {}
    seams = {}
    piece_mats = {}
    for i, hits in contacts.items():
        mats = set()
        piece_seams = []
        for edge, hit in zip(pieces[i][1], hits, strict=True):
            if hit is not None:
                mats.add(hit[0].material)
            elif edge in bridges:
                h1, h2, _, _ = bridges[edge]
                mats.update((h1[0].material, h2[0].material))
            else:
                piece_seams.append(edge)
        if not mats <= RETURN_MATERIALS:
            continue
        seams[i] = piece_seams
        piece_mats[i] = mats

    # Connect across a whole edge, then check direction and multiplicity
    # before accepting any member. A free or repeated edge vetoes the group.
    keys = [[frozenset(edge) for edge in edges] for edges in seams.values()]
    groups = defaultdict(list)
    for i, group in zip(seams, part_components(keys), strict=True):
        groups[group].append(i)
    # Keep the draw order of closed pieces and previously supported pairs.
    for group in sorted(groups.values(), key=lambda members: members[-1]):
        if {mat for i in group for mat in piece_mats[i]} != RETURN_MATERIALS:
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
            if (val := anchors.get(edge)) is not None:
                if isinstance(val, str):
                    votes.add(val)
                else:
                    votes.update(val)
    return all(votes == required if required else bool(votes) for votes in materials.values())


def _return_source(kind, model, meshes, lod, wanted):
    from dsfforza.convert import fh4

    counts = Counter()
    source = {}
    attachment = kind.casefold()
    section = fh4.PANELS.get(attachment, "body")
    bumper = kind in BUMPER_ROLES
    for edge, part, mat, render_pass in _source_edges(model, meshes, lod, wanted):
        counts[edge] += 1
        if fh4.section_name(kind, part) != section:
            continue
        # Keep the authored material as well as its packed technique.
        # Frame and undercarriage are distinct edges of a fender return.
        name = _strip_id_prefix(mat.name).casefold()
        role = fh4.role(kind, part, mat)
        if part == attachment and name == "frame":
            source[edge] = ("dsf_trim_art", "frame")
        elif part == attachment == "fenders" and name in {"undercarriage", "undercarriage_001"}:
            source[edge] = ("dsf_trim_art", "undercarriage")
        elif role == "body_fh4":
            # The painted bumper may share a draw with its embossing.
            source[edge] = ("body_fh4", "paint")
        elif bumper and part == attachment and render_pass == 0x11 and role == "dsf_trim_art":
            # Opaque bumper trim (rubber, undercarriage, plastic, carbon, ...)
            # closes the boundary and votes for the owner, but cannot stand in
            # for frame or paint.
            source[edge] = ("dsf_trim_art", None)
    return counts, source


def _group_boundary(group, pieces, contacts, source, bridges):
    """Collect verified boundary votes, per-edge anchors and pieces with external contacts."""
    anchors = {}
    votes = []
    has_external = set()
    for i in group:
        for edge, hit in zip(pieces[i][1], contacts[i], strict=True):
            if hit is not None:
                has_external.add(i)
                rev = edge[::-1]
                if rev not in source or source[rev][0] != hit[0].material:
                    return None
                votes.append(hit)
                if name := source[rev][1]:
                    anchors[edge] = name
            elif edge in bridges:
                has_external.add(i)
                h1, h2, s1, s2 = bridges[edge]
                votes.extend((h1, h2))
                if names := {name for name in (s1[1], s2[1]) if name}:
                    anchors[edge] = names
    return anchors, votes, has_external


def _closed_returns(kind, model, meshes, body, first, lod, xyz, pieces, contacts, painted, extra=()):
    """Close the whole return before adding any still missing pieces."""
    required = {"paint", "frame"}
    if kind.casefold() == "fenders":
        required.add("undercarriage")
    bridges = _t_junction_bridges(kind, model, meshes, body, first, lod, pieces, contacts, extra=extra)
    groups = list(_return_groups(pieces, contacts, bridges))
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
        if any(
            counts[a, b] != 1 or counts[b, a] != (0 if (a, b) in bridges else 1) for i in group for a, b in edges[i]
        ):
            continue
        resolved = _group_boundary(group, pieces, contacts, source, bridges)
        if resolved is None:
            continue
        anchors, votes, has_external = resolved
        # Every piece with external boundary edges anchors every island directly;
        # seam-enclosed 0-external-edge bridges rely on the full-group closure below.
        if not all(_anchored_islands(edges[i], anchors) for i in group if i in has_external):
            continue
        if not _anchored_islands([e for i in group for e in edges[i]], anchors, required):
            continue
        # Existing paint-only pieces still vote on the owner. Never draw them twice.
        if missing := [pieces[i][0] for i in group if i not in painted]:
            yield np.vstack(missing), votes


_EPS = 1e-12  # IEEE 754 float64 degeneracy guard for exact triangle intersection


def _unit_normal(tri):
    normal = np.cross(tri[1] - tri[0], tri[2] - tri[0])
    length = float(np.linalg.norm(normal))
    return None if length <= _EPS else normal / length


def _plane_interval(dist, proj):
    """Interval [min, max] where a plane-straddling triangle crosses dist == 0."""
    ts = []
    for i in range(3):
        j = (i + 1) % 3
        di, dj = dist[i], dist[j]
        if di == 0.0:
            ts.append(proj[i])
        elif (di < 0.0) != (dj < 0.0):
            ts.append(proj[i] + (proj[j] - proj[i]) * (di / (di - dj)))
    return min(ts), max(ts)


def _coplanar_overlap(a, b, normal):
    """True when coplanar triangles a and b have overlapping 2D interiors."""
    drop = int(np.argmax(np.abs(normal)))
    axes = [k for k in range(3) if k != drop]
    a2, b2 = a[:, axes], b[:, axes]
    for tri in (a2, b2):
        for i in range(3):
            edge = tri[(i + 1) % 3] - tri[i]
            length = float(np.hypot(edge[0], edge[1]))
            if length <= _EPS:
                continue
            axis = np.array((-edge[1] / length, edge[0] / length))
            pa, pb = a2 @ axis, b2 @ axis
            if pa.max() <= pb.min() + _EPS or pb.max() <= pa.min() + _EPS:
                return False
    return True


def _triangles_intersect(a, b):
    """Exact strict interior intersection between two 3D triangles (Möller 1997)."""
    na, nb = _unit_normal(a), _unit_normal(b)
    if na is None or nb is None:
        return False
    da, db = (a - b[0]) @ nb, (b - a[0]) @ na
    if da.min() > _EPS or da.max() < -_EPS or db.min() > _EPS or db.max() < -_EPS:
        return False
    line = np.cross(na, nb)
    line_len = float(np.linalg.norm(line))
    if line_len <= _EPS:
        return _coplanar_overlap(a, b, na)
    if da.min() >= -_EPS or da.max() <= _EPS or db.min() >= -_EPS or db.max() <= _EPS:
        return False
    line /= line_len
    ta0, ta1 = _plane_interval(da, a @ line)
    tb0, tb1 = _plane_interval(db, b @ line)
    return max(ta0, tb0) + _EPS < min(ta1, tb1)


def _intersects_shell(screen_tris, shell_tris, shell_lo, shell_hi):
    """True if any triangle in screen_tris strictly intersects any triangle in shell_tris."""
    screen_tris = np.asarray(screen_tris, dtype=np.float64)
    grp_lo, grp_hi = screen_tris.min(axis=(0, 1)), screen_tris.max(axis=(0, 1))
    cand = np.flatnonzero(np.all(shell_hi >= grp_lo, axis=1) & np.all(shell_lo <= grp_hi, axis=1))
    if not len(cand):
        return False
    c_tris, c_lo, c_hi = shell_tris[cand], shell_lo[cand], shell_hi[cand]
    for tri in screen_tris:
        t_lo, t_hi = tri.min(axis=0), tri.max(axis=0)
        hits = np.flatnonzero(np.all(c_hi >= t_lo, axis=1) & np.all(c_lo <= t_hi, axis=1))
        if any(_triangles_intersect(tri, c_tris[j]) for j in hits):
            return True
    return False


def _fender_shell(model, meshes, lod):
    """Opaque unmerged non-backing fenders_a_LOD* bounds and triangles at this LOD."""
    from dsfforza.convert import fh4

    prefix = PREFIX["fenders"]
    chunks = []
    for mesh, _, mat, lods, _ in meshes:
        if (
            lod not in lods
            or mesh.render_pass != 0x11
            or not mesh.name.lower().startswith(prefix)
            or "|" in mesh.name
            or _strip_id_prefix(mat.name).casefold() == "backfacinggeo"
        ):
            continue
        xyz, _, _, indices = fh4.decode(model, mesh)
        if len(indices):
            chunks.append(xyz[indices.reshape(-1, 3)])
    if not chunks:
        return None
    tris = np.concatenate(chunks, axis=0).astype(np.float64)
    return tris.min(axis=(0, 1)), tris.max(axis=(0, 1)), tris


def _free_fender_screens(model, meshes, lod, xyz, pieces):
    """Disconnected, centreline-straddling interior screens contained within fenders_a."""
    from dsfforza.convert.damage.parts import part_components

    if not pieces:
        return
    keys = [[frozenset(edge) for edge in edges] for _, edges in pieces]
    groups = defaultdict(list)
    for i, group in enumerate(part_components(keys)):
        groups[group].append(i)
    centred = []
    for group in sorted(groups.values(), key=lambda members: members[-1]):
        tris = np.vstack([pieces[i][0] for i in group])
        pts = xyz[np.unique(tris)]
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        if lo[0] < 0.0 < hi[0]:
            centred.append((group, tris, lo, hi))
    if not centred:
        return
    shell = _fender_shell(model, meshes, lod)
    if shell is None:
        return
    shell_lo, shell_hi, shell_tris = shell
    contained = [(g, t) for g, t, lo, hi in centred if np.all(lo >= shell_lo) and np.all(hi <= shell_hi)]
    if not contained:
        return
    all_edges = {
        i: [edge for tri in xyz[pieces[i][0]].tolist() for edge in _edges(tuple(map(tuple, tri)))]
        for group, _ in contained
        for i in group
    }
    wanted = {e for values in all_edges.values() for e in values}
    wanted |= {(b, a) for a, b in wanted}
    counts = Counter()
    non_backing = set()
    for edge, _, mat, _ in _source_edges(model, meshes, lod, wanted):
        counts[edge] += 1
        if _strip_id_prefix(mat.name).casefold() != "backfacinggeo":
            non_backing.add(edge)
    tri_lo, tri_hi = shell_tris.min(axis=1), shell_tris.max(axis=1)
    for group, tris in contained:
        boundary = Counter(edge for i in group for edge in pieces[i][1])
        if any(n != 1 or (b, a) in non_backing for (a, b), n in boundary.items()):
            continue
        group_edges = [edge for i in group for edge in all_edges[i]]
        if any(
            counts[a, b] != 1 or counts[b, a] != (0 if boundary[a, b] and not boundary[b, a] else 1)
            for a, b in group_edges
        ):
            continue
        if _intersects_shell(xyz[tris], shell_tris, tri_lo, tri_hi):
            continue
        yield tris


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


def _mat_base(mat) -> str:
    name = getattr(mat, "name", None)
    return _strip_id_prefix(name.split("|")[0]).lower() if isinstance(name, str) else ""


def _is_root_unskinned(model, mesh) -> bool:
    skin = getattr(mesh, "skinning_elements_count", 0)
    if not isinstance(skin, int) or isinstance(skin, bool) or skin:
        return False
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    idx = getattr(mesh, "bone_index", None)
    return (
        isinstance(bones, (list, tuple))
        and isinstance(idx, int)
        and not isinstance(idx, bool)
        and 0 <= idx < len(bones)
        and getattr(bones[idx], "name", None) == "root"
    )


def _is_inner_backing_candidate(kind: str, model, mesh, mat) -> bool:
    rp = getattr(mesh, "render_pass", None)
    if isinstance(rp, bool) or rp != 0x11 or not _is_root_unskinned(model, mesh):
        return False
    base = _mat_base(mat)
    if kind == "Fenders":
        return base.startswith("undercarriage")
    if kind == "BumperF":
        return any(tok in base for tok in RADIATOR_TOKENS)
    return False


def _position_components(xyz: np.ndarray, tris: np.ndarray) -> list[np.ndarray]:
    """Partition triangles (T, 3) into exact position-welded connected components."""
    from dsfforza.convert.damage.parts import part_components

    if not len(tris):
        return []
    pts = list(map(tuple, xyz.tolist()))
    keys = [[pts[a], pts[b], pts[c]] for a, b, c in tris.tolist()]
    groups: dict[int, list[int]] = defaultdict(list)
    for ti, group in enumerate(part_components(keys)):
        groups[group].append(ti)
    return [np.asarray(idxs, dtype=np.intp) for idxs in groups.values()]


def _collect_kind_draws(kind: str, entries, panes):
    """Gather candidate and opaque non-frame skin draws across all exterior models of `kind`."""
    from dsfforza.convert import fh4

    target_sec = "body" if kind == "Fenders" else "bumperFa"
    raw_draws = []
    has_candidate = False
    for model, mask, shift in entries:
        att = getattr(model, "attachment", None)
        att_path = att[1] if isinstance(att, (tuple, list)) and len(att) >= 2 else None
        for mesh, part, mat, lods, _ in fh4.selected_meshes(kind, model, mask, panes):
            rp = getattr(mesh, "render_pass", None)
            if not lods or isinstance(rp, bool) or rp != 0x11:
                continue
            if (
                fh4.section_name(kind, part, mesh_name=getattr(mesh, "name", None), attachment_path=att_path)
                != target_sec
            ):
                continue
            mname = getattr(mat, "name", None)
            if not isinstance(mname, str) or _strip_id_prefix(mname).casefold() == "backfacinggeo":
                continue
            if _mat_base(mat) == "frame":
                continue
            is_cand = _is_inner_backing_candidate(kind, model, mesh, mat)
            has_candidate = has_candidate or is_cand
            raw_draws.append((is_cand, model, mesh, shift, lods))
    if not has_candidate:
        return [], []
    cands, skins = [], []
    for is_cand, model, mesh, shift, lods in raw_draws:
        xyz, _, _, indices = fh4.decode(model, mesh, shift)
        tris = indices.reshape(-1, 3)
        if not len(tris):
            continue
        item = (model, mesh, xyz, tris, frozenset(lods))
        (cands if is_cand else skins).append(item)
    return cands, skins


def _eval_inner_backing_lod(kind: str, lod: int, cands: list, skins: list, plan: dict) -> None:
    """Apply zero-fit topological invariants per position-welded component at `lod`."""
    skin_pts: set[tuple[float, float, float]] = set()
    skin_chunks = []
    for _, _, s_xyz, s_tris, s_lods in skins:
        if lod not in s_lods:
            continue
        skin_pts.update(map(tuple, s_xyz[np.unique(s_tris)].tolist()))
        skin_chunks.append(s_xyz[s_tris])
    if not skin_chunks:
        return
    skin_tris = np.concatenate(skin_chunks, axis=0).astype(np.float64)
    skin_lo, skin_hi = skin_tris.min(axis=(0, 1)), skin_tris.max(axis=(0, 1))
    skin_tlo, skin_thi = skin_tris.min(axis=1), skin_tris.max(axis=1)
    check_recess = kind == "BumperF"

    for model, mesh, xyz, tris, lods in cands:
        if lod not in lods:
            continue
        routed = np.zeros(len(tris), dtype=bool)
        for idxs in _position_components(xyz, tris):
            ctris = tris[idxs]
            cpts = xyz[np.unique(ctris)]
            lo, hi = cpts.min(axis=0), cpts.max(axis=0)
            # 1. Centreline-straddling (cannot belong to a single L/R wing 33/34).
            if not (lo[0] < 0.0 < hi[0]):
                continue
            # 3. Strictly inboard in X of the opaque non-frame skin.
            if not (lo[0] >= skin_lo[0] and hi[0] <= skin_hi[0]):
                continue
            # 5 (BumperF only). Strictly recessed behind the front bumper nose (Forza -Z forward).
            if check_recess and not (lo[2] > skin_lo[2]):
                continue
            # 2. Zero shared-vertex contacts with opaque non-frame skin.
            if not set(map(tuple, cpts.tolist())).isdisjoint(skin_pts):
                continue
            # 4. Zero strict 3D triangle intersections against opaque non-frame skin.
            if _intersects_shell(xyz[ctris], skin_tris, skin_tlo, skin_thi):
                continue
            routed[idxs] = True
        if routed.any():
            plan[(id(model), id(mesh), lod)] = routed


def plan_stationary_inner_backing(parts, panes) -> dict[tuple[int, int, int], np.ndarray]:
    """Identify topology-verified stationary FH4 inner backing components for `front_struct_fh4`.

    Returns `{(id(model), id(mesh), lod): bool_tri_mask}` for:
    - Stock exterior `Fenders` `undercarriage*` inner wheel-arch tubs;
    - Stock exterior `BumperF` recessed `*radiator*`/`*innercooler*`/`*intercooler*` cores.
    """
    from dsfforza.convert import fh4

    by_kind: dict[str, list] = defaultdict(list)
    for kind, model, mask, shift, rear in parts:
        if rear:
            continue
        k = fh4.part_type(kind)
        if k not in ("Fenders", "BumperF"):
            continue
        groups = getattr(model, "draw_groups", 0)
        meshes = getattr(model, "meshes", None)
        if (
            not isinstance(groups, int)
            or isinstance(groups, bool)
            or not (groups & fh4.EXTERIOR)
            or not isinstance(meshes, (list, tuple))
        ):
            continue
        by_kind[k].append((model, mask, shift))

    plan: dict[tuple[int, int, int], np.ndarray] = {}
    for kind, entries in by_kind.items():
        cands, skins = _collect_kind_draws(kind, entries, panes)
        if not cands or not skins:
            continue
        for lod in sorted({lod for *_, lods in cands for lod in lods}):
            _eval_inner_backing_lod(kind, lod, cands, skins, plan)
    return plan


def _collect_lod(kind, model, meshes, body, first, lod, xyz, normals, pieces, colour, *, platform, bumper, extra=()):
    contacts = dict(_contacts(body, body.subsections[first:], lod, pieces, extra=extra))
    painted = set()
    if not bumper:
        for i, hits in contacts.items():
            direct = [hit for hit in hits if hit]
            materials = {sub.material for sub, _ in direct}
            if materials == {"body_fh4"} or (platform and "body_fh4" in materials):
                painted.add(i)
                yield Backing(lod, xyz, normals, pieces[i][0], colour, direct, CHASSIS if platform else None)
    if platform:
        for tris, hits in _platform_trim(model, meshes, lod, xyz, pieces, contacts, painted):
            yield Backing(lod, xyz, normals, tris, colour, hits, CHASSIS)
        return
    role = BUMPER_ROLES.get(kind, FRONT_STRUCTURE)
    for tris, hits in _closed_returns(
        kind, model, meshes, body, first, lod, xyz, pieces, contacts, painted, extra=extra
    ):
        yield Backing(lod, xyz, normals, tris, colour, hits, role)
    if not bumper:
        for tris in _free_fender_screens(model, meshes, lod, xyz, pieces):
            yield Backing(lod, xyz, normals, tris, colour, [], FRONT_STRUCTURE)


def collect(kind, model, mask, body, first, *, extra=()):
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
    for mesh, part, mat, lods, _ in meshes:
        if (
            not lods
            or mesh.render_pass != 0x11
            or not mesh.name.lower().startswith(prefix)
            or "|" in mesh.name
            or _strip_id_prefix(mat.name).casefold() != "backfacinggeo"
            or model.backing_flags.get(mat.name) != 0
            or mat.params.shader_name != "simplediffuse"
            or fh4.role(kind, part, mat) is not None
        ):
            continue
        param = mat.params.parameters.get(DIFFUSE)
        if param is None or param.type != 1:
            continue
        colour = tuple(round(paint.linear_to_srgb(x) * 255) for x in param.value[:3])
        xyz, normals, _, indices = fh4.decode(model, mesh)
        pieces = list(_pieces(xyz, indices))
        for lod in lods:
            yield from _collect_lod(
                kind,
                model,
                meshes,
                body,
                first,
                lod,
                xyz,
                normals,
                pieces,
                colour,
                platform=platform,
                bumper=bumper,
                extra=extra,
            )


def _resolve_owner(piece, assign, roles):
    if piece.contacts:
        return piece.owner(assign)
    if piece.required_role is None:
        return None
    matches = [pair for pair, role in roles.items() if role == piece.required_role]
    return matches[0] if len(matches) == 1 else None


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
        if piece.lod != lod or (pair := _resolve_owner(piece, assign, roles)) not in roles:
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
