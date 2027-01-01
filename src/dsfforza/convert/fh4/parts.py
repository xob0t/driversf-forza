"""Assemble stock models into exterior and driver sections."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import PureWindowsPath

import numpy as np

from dsfforza.convert import (
    fh4_aero,
    fh4_backing,
    fh4_doors,
    fh4_emblems,
    fh4_emboss,
    fh4_ext_badges,
    fh4_forzavista,
    fh4_glass,
    fh4_paint,
)
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.uv import _closest
from dsfforza.convert.fh4_dials import DialSection, GaugeCover
from dsfforza.formats import carbin

from .clips import dial_bindings
from .lids import (
    LidSection,
    RootLidTracker,
    _ancestor_lid,
    _attachment_stem,
    _lid_bind,
    _mesh_tokens,
)
from .materials import (
    COCKPIT,
    EXTERIOR,
    INTERIOR_BANNER,
    PANELS,
    SIZE,
    WINDSCREEN_LIVERY,
    _mesh_role_base,
    exterior_pure_metal,
    inner_panes,
    pane_position,
    part_type,
)
from .mesh import _MeshPool, decode, indicator_faces, mesh_data, section_for_mesh
from .scene import stock
from .selection import DRIVER_PANELS, defroster_overlay, driver_binding, insert_panels, selected_meshes
from .wheels import _bind_dial_vertices, _shared_rim, _wheel_models

# Stock exterior mesh tokens, including joined L/R draws and the spellings
# under Chassis/exhaust_a.modelbin. The DB5 Bond's exhaustTrim is a gadget.
# See research/fh4-import.md, "Exhaust identity" and research/upvh.md, #1257.
_EXHAUST_PARTS = {
    "exhaust",
    "exhaustl",
    "exhaustr",
    "exhaustc",
    "exhausta",
    "exhaustla",
    "exhaustra",
    "exhaustcustom",
    "exhaustlcustom",
    "exhaustrcustom",
    "exhaustclivery",
    "exhaustllivery",
    "exhaustrlivery",
}


def _exhaust_mesh(name, model, spec):
    # Every component must be a pipe. Even exhaust_a.modelbin can also
    # contain a bumper frame. LF/RF are forward runs, and labels are decals.
    name = name.casefold()
    if "exhaus" not in name and "exaust" not in name:
        return False
    make = spec.media.partition("_")[0].casefold()
    for draw in name.split("|"):
        part, _, rest = draw.removeprefix(make + "_").partition("_")
        if rest.startswith("label_"):
            return False
        if part in _EXHAUST_PARTS:
            continue
        if part not in {"exaustl", "exaustc", "exhausr"}:
            return False
        if PureWindowsPath(model.attachment[1]).stem.casefold().partition("_")[0] != "exhaust":
            return False
    return True


def _pipe_surface(material):
    slot = material.name.casefold().partition("|")[0]
    if slot in {"exhausthole", "exhaust_hole"}:
        return "bore"
    if slot.startswith("tailpipe"):
        return "wall"
    return None


def _pipe_draw(model, mesh, mat, spec):
    if not _exhaust_mesh(mesh.name, model, spec):
        return False
    # A complete named wall and bore isolate the pipe from the surround
    # (KTM X-Bow). Either alone can name only part of the visible tube.
    if _pipe_surface(mat):
        return True
    surfaces = {
        _pipe_surface(model.materials[m.material_id])
        for m in model.meshes
        if m.name == mesh.name
        and m.levels_of_detail == mesh.levels_of_detail
        and m.material_id >= 0
        and m.render_pass & 16  # Same visible pass bit as selection.selected_meshes.
    }
    return not {"wall", "bore"} <= surfaces


def _exhaust_binding(kind, section, model, mesh, mat, spec):
    # The Isetta's Suspension attachment names a rear shock ExhaustR (#1257).
    # The exhaust section counts in full, even without an ExhaustDraw tag.
    if kind == "Suspension":
        return ("body" if section == "exhaust" else section), False
    return section, section != "exhaust" and _pipe_draw(model, mesh, mat, spec)


@dataclass
class ExhaustDraw(carbin.SubSection):
    """Retain the exhaust identity through split_exposed without moving the draw."""

    is_exhaust = True
    assembly: str | None = field(compare=False)


@dataclass
class FenderSection(carbin.SubSection):
    """Retain stock FH4 Fenders identity through split_exposed without moving the draw."""

    assembly: str | None = field(default=None, compare=False)


@dataclass
class BumperRadiatorSection(carbin.SubSection):
    """Retain stock FH4 BumperF recessed radiator identity for legacy-host role-37 gating."""

    assembly: str | None = field(default=None, compare=False)


_FENDER_EXCLUDE_PREFIXES = ("trunkbay", "storagerbay", "enginebay", "wiper", "wingmirror", "mirrorbase")


def _load_archive_skeleton(archive):
    """Read `scene/*_skeleton.gr2` once per archive, failing closed on mocks/stubs."""
    namelist = getattr(archive, "namelist", None)
    read_fn = getattr(archive, "read", None)
    if not callable(namelist) or not callable(read_fn):
        return None
    try:
        sk_name = fh4_doors._skeleton_member(archive)
        if sk_name is None:
            return None
        from dsfforza.formats import fh4_skeleton

        return fh4_skeleton.read_skeleton(read_fn(sk_name))
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return None


def _is_fender_draw(
    kind: str,
    ext_name: str,
    model,
    mesh,
    part: str,
    mat,
    *,
    lid_bind=None,
    origin=None,
    dial=None,
    exhaust: bool = False,
    aero=None,
    skeleton=None,
) -> bool:
    """True for exterior front-fender draws from `kind == 'Fenders'` (excluding lid-boned
    draws, stationary bays, wipers, rear fender*LR/RR, mirrors, and undercarriage liners)."""
    if (
        kind.casefold() != "fenders"
        or ext_name != "body"
        or lid_bind is not None
        or origin is not None
        or dial is not None
        or exhaust
    ):
        return False
    mat_name = getattr(mat, "name", None)
    if isinstance(mat_name, str):
        mlow = mat_name.lower()
        if "undercarr" in mlow or "bedliner" in mlow:
            return False
    tokens = _mesh_tokens(getattr(mesh, "name", ""))
    if part:
        tokens.append(part.lower())
    stem = _attachment_stem(model)
    if stem:
        tokens.append(stem)
    for tok in tokens:
        if tok.startswith(_FENDER_EXCLUDE_PREFIXES):
            return False
        if tok.startswith("fender") and tok.endswith(("lr", "rr")):
            return False
    bones = getattr(getattr(model, "skeleton", None), "bones", None)
    idx = getattr(mesh, "bone_index", None)
    animated = {n.casefold() for n in aero.affected_bones} if aero else set()
    return _ancestor_lid(bones, idx, animated, skeleton=skeleton) is None


@dataclass(slots=True)
class _BackingPoint:
    position: tuple[float, float, float]


class _VertexChunks:
    """Accumulate draws in index order until the section is complete."""

    def __init__(self):
        self.chunks = []
        self.offsets = [0]
        self.points = {}

    def __len__(self):
        return self.offsets[-1]

    def extend(self, vertices):
        self.chunks.append(vertices)
        self.offsets.append(len(self) + len(vertices))

    def __getitem__(self, index):
        # Only fh4_backing reads unfinished pools. It hashes the endpoints
        # of every edge, so unpack just the positions of each draw it visits.
        if index not in self.points:
            i = bisect_right(self.offsets, index) - 1
            xyz = carbin.pool_arrays(self.chunks[i])[0]
            points = map(_BackingPoint, map(tuple, xyz.tolist()))
            self.points.update(enumerate(points, self.offsets[i]))
        return self.points[index]

    def copy(self):
        # The shared wheel forks before the two axle-specific rotor draws.
        result = _VertexChunks()
        result.chunks = self.chunks.copy()
        result.offsets = self.offsets.copy()
        return result

    def finish(self):
        if not self.chunks or not all(isinstance(chunk, _MeshPool) for chunk in self.chunks):
            return [v for chunk in self.chunks for v in chunk]
        # FH4 has no trailing AO bytes. Give each section its own arrays even
        # when the same decoded mesh feeds multiple LODs and the driver view.
        channels = [carbin.pool_arrays(chunk)[:4] for chunk in self.chunks]
        arrays = tuple(np.concatenate(group) for group in zip(*channels, strict=True))
        return _MeshPool((*arrays, None), np.concatenate([chunk.numpy_uv for chunk in self.chunks]))


def _finish_sections(sections):
    for sec in sections:
        if isinstance(getattr(sec, "lod_vertices", None), _VertexChunks):
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()
            _bind_dial_vertices(sec)


def _add_indicators(sections, name, lods, xyz, vertices, indices, origin, *, fender=False, assembly=None):
    before = len(sections[name].subsections) if name in sections else 0
    channels = carbin.pool_arrays(vertices)[:4]
    for side, used, local in indicator_faces(xyz, indices):
        arrays = tuple(channel[used] for channel in channels)
        subset = _MeshPool((*arrays, None), vertices.numpy_uv[used])
        for lod in lods:
            _add_mesh(sections, name, lod, side, subset, local, origin=origin, fender=fender, assembly=assembly)
    return sections[name].subsections[before:] if name in sections else []


def add(
    sections,
    name,
    lod,
    tech,
    vertices,
    indices,
    *,
    emblem=None,
    origin=None,
    dial=None,
    assembly=None,
    lid_bind=None,
    exhaust=False,
    fender=False,
    bumper_radiator=False,
    batch=False,
):
    zero = (0.0, 0.0, 0.0)
    if name not in sections:
        factory = _VertexChunks if batch else list
        sections[name] = carbin.Section(name, zero, zero, zero, factory(), factory())
    sec = sections[name]
    pool = sec.lod_vertices if lod else sec.lod0_vertices
    args = tech, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, (indices + len(pool)).tolist()
    if origin is not None:
        sub = fh4_glass.DoorSection(*args, origin)
    elif dial is not None:
        sub = DialSection(*args, tuple(vertices), len(pool), dial)
    elif lid_bind is not None:
        sub = LidSection(*args, lid_bind, assembly)
    elif exhaust:
        sub = ExhaustDraw(*args, assembly)
    elif fender:
        sub = FenderSection(*args, assembly)
    elif bumper_radiator:
        sub = BumperRadiatorSection(*args, assembly)
    elif assembly:
        sub = fh4_forzavista.DrivingSection(*args, assembly)
    else:
        sub = carbin.SubSection(*args) if emblem is None else fh4_emblems.Emblem(*args, emblem)
    pool.extend(vertices)
    sec.subsections.append(sub)


# Standalone add() callers (including right spinners) need a finished section immediately.
_add_mesh = partial(add, batch=True)


def models(lib, scene, tyres, spec, *, hidden=()):
    for attachment, md in enumerate(stock(scene)):
        kind = part_type(md.type)
        if not md.draw_groups & (EXTERIOR | COCKPIT) or kind in ("ControlArm", "Plate", "Wheels"):
            continue
        if md.bone_name != "<root>":
            raise ValueError(md.bone_name)
        model = fh4_paint.apply(lib, md)
        model.draw_groups = md.draw_groups
        model.attachment = attachment, md.path
        if kind.casefold() in fh4_backing.PREFIX and md.draw_groups & EXTERIOR:
            model.backing_flags = getattr(md, "paint_flags", {})
        # A nonzero group or a scene override can replace the material.
        for mat in model.materials:
            if getattr(mat, "params", None) and mat.params.shader_name == WINDSCREEN_LIVERY:
                mat.banner_flags = getattr(md, "paint_flags", {}).get(mat.name)
        yield kind, model, md.levels_of_detail, 0, False
    front, rear = tyres
    shared = _shared_rim(scene, tyres)
    yield from _wheel_models(lib, scene, front, spec.tyre, hidden, rear=False, shared=shared)
    if not shared:
        source = front if rear is None else rear
        yield from _wheel_models(lib, scene, source, spec.rear_tyre or spec.tyre, hidden, rear=True)


def detached_dash(xyz, indices, hubs):
    # A cabin component beyond both the wheelbase AND the outer track cannot
    # belong to the dashboard. All 783 scenes surveyed in research/fh4-import.md.
    points = xyz[np.asarray(indices)]
    lo, hi = points.min(axis=0), points.max(axis=0)
    return all(hi[i] < min(h[i] for h in hubs) or lo[i] > max(h[i] for h in hubs) for i in (0, 2))


# FH4 PC digital instrument shaders (research/fh4-digital-gauges.md, #935).
_DIGITAL_SHADERS = frozenset({"digitalgauge", "digitalgauge_clearcoat"})


def _fixed_dash_display(model, mesh, name):
    """True for a rigid chassis-root Dash display draw (never steering-wheel or moving bones).

    DSF digital display quads live in the chassis-fixed cockpit frame. Across all 759 FH4
    stock player scenes (research/fh4-digital-gauges.md, #935 Part 8A), 217/245 Dash
    digitalgauge draws are rigid root-bone interior meshes; the other 28 sit on
    boneSteeringWheelSpindle (22 steeringwheel + 2 interior nav/gaugecluster draws),
    boneStorage_002 (1), or needle bones (3).
    """
    if name != "interior" or mesh.skinning_elements_count or mesh.morph_weights_count:
        return False
    bones = model.skeleton.bones
    return 0 <= mesh.bone_index < len(bones) and bones[mesh.bone_index].name == "root"


def _window_panels(parts, panes, archive, door_panes, door_bones=None):
    bindings = {}
    panels = insert_panels(parts, panes)
    inserts = fh4_glass.front_inserts(parts, panes)
    panels.update({part: DRIVER_PANELS[part] + "_fh4" for part in inserts})
    # Leave ordinary sections intact. The host may hold a source door shut.
    if door_panes is not None:
        candidates = fh4_glass.door_panes(parts, panes, archive, bindings=bindings) - panels.keys()
        door_panes.update(DRIVER_PANELS[p] for p in candidates)
        bindings = dict(bindings[p] for p in candidates)
    if door_bones is not None:
        bindings = fh4_doors.door_bindings(parts, panes, archive, known=bindings)
        door_bones.update(bindings)
    return panels, inserts, bindings


class _DriverMeshes:
    def __init__(self, cabin, cabin_routes=None, cabin_emboss=None):
        self.cabin = cabin
        self.cabin_routes = cabin_routes or {}
        self.cabin_emboss = cabin_emboss
        self.pods = []
        self.clusters = []
        self.root_links = []

    def add(
        self,
        section,
        material,
        model,
        mesh,
        vertices,
        indices,
        *,
        origin=None,
        dial=None,
        dial_alpha=None,
        banner_sheet=None,
        lid_bind=None,
        root_ext=None,
    ):
        if section == "glassgaugepod_fh4":
            self.pods.append(GaugeCover.read(model, mesh, vertices, indices))
            return
        restored = material == fm.CABIN_BADGES or material in fh4_emboss.EMBOSS_MATERIALS
        emb_data = None
        if (uv := self.cabin_routes.get(id(mesh))) is not None and len(indices) == len(uv):
            # Adjacent triangles can require different wrap translations
            # at a shared vertex. Keep all original triangle positions so
            # fit_wheel sees the same points on the same steering section.
            xyz, nrm = carbin.pool_arrays(vertices)[:2]
            vertices = _MeshPool((xyz[indices], nrm[indices], uv, uv, None), np.ones_like(uv, dtype=bool))
            indices = np.arange(len(uv))
            material = fm.CABIN_BADGES
        elif (
            isinstance(self.cabin_emboss, fh4_emboss.CabinEmbossPlan)
            and (emb := self.cabin_emboss.routes.get(id(mesh))) is not None
            and len(indices) == len(emb.uv) == len(emb.tangents)
        ):
            xyz, nrm = carbin.pool_arrays(vertices)[:2]
            uv = emb.uv
            vertices = _MeshPool((xyz[indices], nrm[indices], uv, uv, None), np.ones_like(uv, dtype=bool))
            indices = np.arange(len(uv))
            material = fh4_emboss.EMBOSS_CUTOUT if emb.is_cutout else fh4_emboss.EMBOSS_OPAQUE
            base = len(self.cabin[section].lod0_vertices) if section in self.cabin else 0
            emb_data = fh4_emboss.EmbossSubData(self.cabin_emboss, emb.spec, emb.tangents, base)
        _add_mesh(self.cabin, section, 0, material, vertices, indices, origin=origin, dial=dial, lid_bind=lid_bind)
        if emb_data is not None:
            self.cabin[section].subsections[-1].emboss = emb_data
        if dial_alpha is not None:
            self.cabin[section].subsections[-1].dial_alpha = dial_alpha
        if banner_sheet is not None:
            self.cabin[section].subsections[-1].banner_sheet = banner_sheet
        if restored:
            # A previously suppressed slot adds points to the hub. These
            # must not affect the rim fit shared with the exterior.
            self.cabin[section].subsections[-1].driver_only_overlay = True
        if root_ext is not None and lid_bind is None and origin is None and dial is None:
            self.root_links.append((*root_ext, section, len(self.cabin[section].subsections) - 1))
        if section == "glassgaugecluster_fh4":
            self.clusters.append(GaugeCover.read(model, mesh, vertices, indices))

    def finish(self):
        # Dash can precede Gauges. Only an emitted driver cover can replace
        # a duplicate pod. Both exterior draws keep their original materials.
        for pod in self.pods:
            if not any(pod.duplicates(cluster) for cluster in self.clusters):
                _add_mesh(self.cabin, "glassgaugepod_fh4", 0, "glass", pod.vertices, pod.indices)

    def sync_root_lids(self, sections):
        """Mirror RootLidTracker's exterior Voronoi promotions onto their paired DriverEye draws (#1303)."""
        for ext_name, ext_idx, drv_name, drv_idx in self.root_links:
            ext_sub = sections[ext_name].subsections[ext_idx]
            if not isinstance(ext_sub, LidSection):
                continue
            drv_sec = self.cabin[drv_name]
            drv_sub = drv_sec.subsections[drv_idx]
            if type(drv_sub) is carbin.SubSection:
                lid_sub = LidSection(
                    drv_sub.material,
                    drv_sub.lod,
                    drv_sub.index_type,
                    drv_sub.uv_transform,
                    drv_sub.indices,
                    ext_sub.lid_bind,
                    None,
                )
                if (dial_alpha := getattr(drv_sub, "dial_alpha", None)) is not None:
                    lid_sub.dial_alpha = dial_alpha
                if (banner_sheet := getattr(drv_sub, "banner_sheet", None)) is not None:
                    lid_sub.banner_sheet = banner_sheet
                drv_sec.subsections[drv_idx] = lid_sub


def _fork_rear_wheel(sections, *, shared, kind):
    if shared and kind == "Brakes" and "rear_wheel" not in sections:
        # The common rim and tyre precede both rotors. Fork their
        # lists before the first brake, even if only LF is present.
        wheel = sections["wheel"]
        sections["rear_wheel"] = replace(
            wheel,
            lod_vertices=wheel.lod_vertices.copy(),
            lod0_vertices=wheel.lod0_vertices.copy(),
            subsections=wheel.subsections.copy(),
        )


def _door_origin(bindings, door_bones, kind, model, mesh, part, mat, *, dial=None, skeleton=None):
    if dial is not None:
        return None
    if door_bones is not None:
        return fh4_doors.door_origin(bindings, kind, model, mesh, part, mat, skeleton=skeleton)
    return fh4_glass.door_origin(bindings, kind, model, mesh, part, mat)


def _dial_alpha_vertices(model, decoded, vertices, *, cell, sheet):
    """Build DriverEye vertex pool with UV0 mapped to gayge_001 (cell) or native unwrapped t16 (sheet)."""
    start = decoded[2]
    xyz, nrm = carbin.pool_arrays(vertices)[:2]
    if (
        len(xyz) != len(decoded[0])
        or not getattr(model, "uvs", None)
        or start < 0
        or start + len(xyz) > len(model.uvs[0])
    ):
        return None
    raw_uv = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
    if raw_uv.ndim != 2 or raw_uv.shape != (len(xyz), 2) or not np.isfinite(raw_uv).all():
        return None
    if cell is not None:
        window, pos = cell
        uv = (window.pixels(raw_uv) + pos) / SIZE
    elif sheet is not None:
        # Undo the reader's V flip into source texture coordinates for decals.plan_cockpit.
        uv = np.column_stack((raw_uv[:, 0], 1.0 - raw_uv[:, 1]))
    else:
        return None
    if not np.isfinite(uv).all():
        return None
    return _MeshPool((xyz, nrm, uv, uv, None), np.ones((len(xyz), 2), dtype=bool))


def _dial_alpha_maps(sheets):
    """Return (dial_alpha_cells, dial_alpha_sheets) dicts from `sheets`, failing closed on stubs/mocks."""
    cells = getattr(sheets, "dial_alpha_cells", None)
    alpha_sheets = getattr(sheets, "dial_alpha_sheets", None)
    return (
        cells if isinstance(cells, dict) else {},
        alpha_sheets if isinstance(alpha_sheets, dict) else {},
    )


def _driver_dial_alpha(model, mesh, decoded, vertices, sheets, material):
    """Override DriverEye vertices and material when (model, mesh) is a planned alpha-cutout dial."""
    key = (id(model), id(mesh))
    alpha_cells, alpha_sheets = _dial_alpha_maps(sheets)
    cell = alpha_cells.get(key)
    sheet = alpha_sheets.get(key)
    if (cell is None and sheet is None) or decoded is None:
        return material, vertices, None
    alpha_verts = _dial_alpha_vertices(model, decoded, vertices, cell=cell, sheet=sheet)
    if alpha_verts is None:
        return material, vertices, None
    return "z_gauge_emissive_alpha", alpha_verts, sheet


def _banner_sheets(sheets):
    """Return banner_sheets dict from `sheets`, failing closed on stubs/mocks."""
    banners = getattr(sheets, "banner_sheets", None)
    return banners if isinstance(banners, dict) else {}


def _banner_vertices(model, decoded, vertices):
    """Build DriverEye vertex pool with unwrapped source UV0 (undoing reader V flip)."""
    if decoded is None:
        return None
    start = decoded[2]
    xyz, nrm = carbin.pool_arrays(vertices)[:2]
    if (
        len(xyz) != len(decoded[0])
        or not getattr(model, "uvs", None)
        or start < 0
        or start + len(xyz) > len(model.uvs[0])
    ):
        return None
    raw_uv = np.asarray(model.uvs[0][start : start + len(xyz)], dtype=float)
    if raw_uv.ndim != 2 or raw_uv.shape != (len(xyz), 2) or not np.isfinite(raw_uv).all():
        return None
    uv = np.column_stack((raw_uv[:, 0], 1.0 - raw_uv[:, 1]))
    if not np.isfinite(uv).all():
        return None
    return _MeshPool((xyz, nrm, uv, uv, None), np.ones((len(xyz), 2), dtype=bool))


def _emit_driver_mesh(
    driver_meshes,
    cabin,
    displays,
    *,
    kind,
    part,
    mat,
    name,
    tech,
    model,
    mesh,
    xyz,
    vertices,
    indices,
    decoded,
    sheets,
    origin,
    dial,
    lid_bind,
    root_ext,
    digital,
    banner_sheet=None,
):
    section, material = driver_binding(kind, part, mat, name, tech, render_pass=mesh.render_pass, source=(model, mesh))
    drv_vertices, drv_dial_alpha, drv_banner = vertices, None, None
    if banner_sheet is not None:
        drv_vertices = _banner_vertices(model, decoded, vertices)
        if drv_vertices is None:
            return
        drv_banner = banner_sheet
        material = INTERIOR_BANNER
    elif dial is None:
        material, drv_vertices, drv_dial_alpha = _driver_dial_alpha(model, mesh, decoded, vertices, sheets, material)
    driver_meshes.add(
        section,
        material,
        model,
        mesh,
        drv_vertices,
        indices,
        origin=origin,
        dial=dial,
        dial_alpha=drv_dial_alpha,
        banner_sheet=drv_banner,
        lid_bind=lid_bind,
        root_ext=root_ext,
    )
    if digital and (kind == "Gauges" or (section == "interior" and origin is None)):
        start = decoded[2]
        uv = np.asarray(model.uvs[0][start : start + len(xyz)])
        displays.append((section, cabin[section].subsections[-1], uv, indices))


def _emit_deferred_cockpit(deferred_cockpit, driver_meshes, sheets, hubs, bindings, door_bones, *, skeleton=None):
    for kind, part, mat, name, tech, model, mesh, shift in deferred_cockpit:
        xyz, vertices, indices, badge = mesh_data(
            model,
            mesh,
            mat,
            part,
            shift,
            sheets,
            lamp=fm.classify(tech) == (fm.TEXTURED, fm.LIGHTS),
            chrome=tech == "chrome",
        )
        if not len(indices) or (kind == "Dash" and detached_dash(xyz, indices, hubs)):
            continue
        origin = _door_origin(bindings, door_bones, kind, model, mesh, part, mat, skeleton=skeleton)
        section, material = driver_binding(
            kind, part, mat, name, "cockpit_badge" if badge else tech, render_pass=mesh.render_pass
        )
        driver_meshes.add(section, material, model, mesh, vertices, indices, origin=origin)


def _plan_badges(lib, sheets, parts, panes):
    draws = []
    sheets.cabin_routes = {}
    sheets.plan(parts, panes, badge_draws=draws)
    plan = fh4_ext_badges.plan_exterior_badges(draws, lib, sheets.ns)
    sheets.badges = plan.texture()
    return plan.routes


def _exterior_draw(tech, vertices, route):
    if route is None:
        return tech, vertices
    # Keep UV0 for existing swatch consumers. Only the exterior decal reads UV1.
    xyz, nrm, uv, _, _ = carbin.pool_arrays(vertices)
    types = vertices.numpy_uv.copy()
    types[:, 1] = True
    return route.material, _MeshPool((xyz, nrm, uv, route.uv, None), types)


def _view_roles(kind, part, mesh, mat, lods, driver, inserts, sheets, routes, *, model=None):
    if defroster_overlay(kind, part, mesh, mat):
        return None, [], False, None, None, None
    base_tech, exterior, deferred = _mesh_role_base(kind, part, mesh, mat, lods, driver, inserts, sheets, model=model)
    promoted = not deferred and exterior_pure_metal(base_tech, exterior, mat, sheets)
    tech = "chrome" if promoted else base_tech
    # Badge routes override DCC names independently in each view.
    route = routes.get(id(mesh))
    cockpit = tech if deferred else None
    if not tech and driver and id(mesh) in sheets.cabin_routes:
        # A badge may have an otherwise suppressed slot (gls_clear).
        return fm.CABIN_BADGES, [], True, None, None, fm.CABIN_BADGES
    if (
        not tech
        and driver
        and isinstance(sheets.cabin_emboss, fh4_emboss.CabinEmbossPlan)
        and (emb := sheets.cabin_emboss.routes.get(id(mesh)))
    ):
        emb_tech = fh4_emboss.EMBOSS_CUTOUT if emb.is_cutout else fh4_emboss.EMBOSS_OPAQUE
        return emb_tech, [], True, None, None, emb_tech
    if deferred or not tech:
        tech = route.material if route is not None else None
        exterior, driver, promoted = lods, False, False
    # Shared exterior/DriverEye meshes render chrome outside while keeping the
    # pre-promotion technique and diffuse swatch in the DriverEye cockpit.
    drv_tech = base_tech if promoted else tech
    return tech, exterior, driver, cockpit, route, drv_tech


def _emit_lod_with_inner_backing(
    sections,
    *,
    kind,
    ext_name,
    ext_tech,
    ext_vertices,
    indices,
    lods,
    model,
    mesh,
    mat,
    assembly,
    lid_bind,
    exhaust,
    is_fender,
    origin,
    dial,
    route,
    inner_backing,
):
    """Emit exterior LODs, splitting topology-verified inner backing into `front_struct_fh4`."""
    expected = "body" if kind == "Fenders" else ("bumperFa" if kind == "BumperF" else None)
    can_split = (
        inner_backing
        and expected is not None
        and ext_name == expected
        and lid_bind is None
        and origin is None
        and dial is None
        and not exhaust
        and route is None
    )
    tri_arr = indices.reshape(-1, 3) if can_split else None
    is_rad = kind == "BumperF"
    added_ext = []
    for lod in lods:
        rmask = inner_backing.get((id(model), id(mesh), lod)) if can_split else None
        if rmask is None or len(rmask) != len(tri_arr):
            _add_mesh(
                sections,
                ext_name,
                lod,
                ext_tech,
                ext_vertices,
                indices,
                emblem=getattr(mat, "wheel_emblem", None),
                assembly=assembly,
                lid_bind=lid_bind,
                exhaust=exhaust,
                fender=is_fender,
                origin=origin,
                dial=dial,
            )
            added_ext.append(sections[ext_name].subsections[-1])
            continue
        if bool(rmask.all()):
            _add_mesh(
                sections,
                fh4_backing.INNER_BACKING_SECTION,
                lod,
                ext_tech,
                ext_vertices,
                indices,
                assembly=assembly,
                bumper_radiator=is_rad,
            )
            continue
        fs_verts, fs_inv = _extract_sub_pool(ext_vertices, tri_arr[rmask])
        _add_mesh(
            sections,
            fh4_backing.INNER_BACKING_SECTION,
            lod,
            ext_tech,
            fs_verts,
            fs_inv,
            assembly=assembly,
            bumper_radiator=is_rad,
        )
        rem_verts, rem_inv = _extract_sub_pool(ext_vertices, tri_arr[~rmask])
        _add_mesh(
            sections,
            ext_name,
            lod,
            ext_tech,
            rem_verts,
            rem_inv,
            emblem=getattr(mat, "wheel_emblem", None),
            assembly=assembly,
            lid_bind=lid_bind,
            exhaust=exhaust,
            fender=is_fender,
            origin=origin,
            dial=dial,
        )
        added_ext.append(sections[ext_name].subsections[-1])
    return added_ext


def _emit_exterior_lods(
    sections,
    root_lids,
    light_panels,
    *,
    kind,
    ext_name,
    tech,
    vertices,
    indices,
    lods,
    model,
    mesh,
    part,
    mat,
    spec,
    route,
    aero,
    assembly,
    origin,
    dial,
    skeleton=None,
    inner_backing=None,
):
    ext_tech, ext_vertices = _exterior_draw(tech, vertices, route)
    ext_name, exhaust = _exhaust_binding(kind, ext_name, model, mesh, mat, spec)
    lid_bind = (
        _lid_bind(kind, ext_name, ext_tech, model, mesh, part=part, aero=aero, skeleton=skeleton) if lods else None
    )
    is_fender = (
        _is_fender_draw(
            kind,
            ext_name,
            model,
            mesh,
            part,
            mat,
            lid_bind=lid_bind,
            origin=origin,
            dial=dial,
            exhaust=exhaust,
            aero=aero,
            skeleton=skeleton,
        )
        if lods
        else False
    )
    added = _emit_lod_with_inner_backing(
        sections,
        kind=kind,
        ext_name=ext_name,
        ext_tech=ext_tech,
        ext_vertices=ext_vertices,
        indices=indices,
        lods=lods,
        model=model,
        mesh=mesh,
        mat=mat,
        assembly=assembly,
        lid_bind=lid_bind,
        exhaust=exhaust,
        is_fender=is_fender,
        origin=origin,
        dial=dial,
        route=route,
        inner_backing=inner_backing,
    )
    if added:
        subs = sections[ext_name].subsections
        ext_idx = len(subs) - len(added)
        light_panels.record(kind, ext_name, part, model, mesh, added)
        mat_name = getattr(mat, "name", "")
        root_lids.record(
            kind,
            ext_name,
            ext_tech,
            model,
            mesh,
            part,
            lid_bind,
            added,
            mat_name=mat_name if isinstance(mat_name, str) else "",
        )
        root_ext = (ext_name, ext_idx) if lid_bind is None and kind.casefold() in ("hood", "trunk") else None
        return lid_bind, root_ext
    return lid_bind, None


_EXTRA_WINDOW_PANELS = frozenset({"glasslr", "glassrr", "glasslm", "glassrm", "glasst"})


def _window_section_name(kind, part, mat, name, tech, panels):
    if panels and kind in ("Windows", "InteriorWindows") and tech == "window":
        return panels.get(pane_position(part, mat.params.shader_name), name)
    if kind == "Windows" and pane_position(part, mat.params.shader_name) == "glassf" and tech == "frontwindow":
        return "glassF"
    if kind == "Windows" and name == "body" and part in _EXTRA_WINDOW_PANELS:
        return DRIVER_PANELS[part]
    return name


_ROOT_BONES = frozenset({"root", "<root>"})
_TRUNK_LIGHT_BONES = frozenset(
    {
        "bonetrunk",
        "bone_trunk",
        "bonetrunkcustom",
        "bonetrunkfollow",
        "trunkfollow",
        "trunkslavetop",
    }
)
_UNSIDED_HEADLIGHT_PARTS = frozenset({"headlight", "headlightcovers"})
_VORONOI_SNAP = 0.001  # m: CLEAR_PIECE_SNAP from lights.py (1 mm corner snap)
_VORONOI_CHUNK_PAIRS = 65_536
_VORONOI_REL_GUARD = 1.0 + 1e-12
_VORONOI_ABS_GUARD = 1e-15


def _mesh_bone_name(model, mesh) -> str:
    skeleton = getattr(model, "skeleton", None)
    bones = getattr(skeleton, "bones", ())
    idx = getattr(mesh, "bone_index", -1)
    if isinstance(idx, int) and isinstance(bones, (list, tuple)) and 0 <= idx < len(bones):
        name = getattr(bones[idx], "name", None)
        if isinstance(name, str):
            return name
    return "root"


def _mesh_bone_chain(model, mesh, *, skeleton=None) -> tuple[str, ...]:
    """Lowercased bone + ancestor names for a rigid draw (local parent_index + skeleton fallback)."""
    skeleton_local = getattr(model, "skeleton", None)
    bones = getattr(skeleton_local, "bones", ())
    idx = getattr(mesh, "bone_index", -1)
    if not (isinstance(idx, int) and isinstance(bones, (list, tuple)) and 0 <= idx < len(bones)):
        return ("root",)
    chain: list[str] = []
    seen: set[int] = set()
    cur = idx
    while 0 <= cur < len(bones) and cur not in seen:
        seen.add(cur)
        name = getattr(bones[cur], "name", None)
        if not isinstance(name, str):
            break
        chain.append(name.casefold())
        parent = getattr(bones[cur], "parent_index", -1)
        cur = parent if isinstance(parent, int) else -1
    if not chain:
        return ("root",)
    skel_bones = getattr(skeleton, "bones", None)
    if isinstance(skel_bones, dict) and chain[0] not in _ROOT_BONES:
        start = getattr(bones[idx], "name", "")
        exact = start if start in skel_bones else next((k for k in skel_bones if k.casefold() == chain[0]), None)
        seen_s: set[str] = set()
        cur_s = exact
        while cur_s is not None and cur_s not in seen_s and cur_s in skel_bones:
            seen_s.add(cur_s)
            low = cur_s.casefold()
            if low not in chain:
                chain.append(low)
            cur_s = getattr(skel_bones[cur_s], "parent", None)
    return tuple(chain)


def _secondary_family(part: str) -> str:
    if "chmsl" in part or "chml" in part:
        return "chmsl"
    if part.startswith("reverselight"):
        return "rev"
    if "fog" in part or part in ("glasslrfl", "glassrrfl", "lenslrl", "lensrrl"):
        if part.endswith(("lr", "lrbulbs", "lrfl", "lrl")):
            return "fogl"
        if part.endswith(("rr", "rrbulbs", "rrfl", "rrl")):
            return "fogr"
        return "fogc"
    # Check multi-character suffixes before bare single-letter "l"/"r"/"c" so
    # "glassrtl"/"lensrtl"/"glassctl"/"lensctl" never match trailing "l".
    if part.endswith(("rtl", "rbulbs", "rtllivery", "rcustom", "plater", "ltr")) or part == "reflectorr":
        return "r"
    if part.endswith(("ctl", "cbulbs", "cfl", "crl", "ccustom", "ctlcustom", "cemblem", "bc", "bctl")):
        return "c"
    if part.endswith(("ltl", "lbulbs", "ltllivery", "lcustom", "platel")) or part in (
        "taillightl1bulbs",
        "reflectorl",
    ):
        return "l"
    if part.endswith("l"):
        return "l"
    if part.endswith("r"):
        return "r"
    if part.endswith("c"):
        return "c"
    return "other"


def _secondary_merge_family(part: str) -> str:
    """Group L/R secondary lamp parts into one 3D overlap bucket while keeping
    CHMSL, reverse, fog, and center lightbars distinct. Physical left and right
    taillights sit on opposite sides of x=0, so their 3D AABBs only intersect
    when Forza authored an unmirrored bulb inside the opposite side's housing
    (e.g. AUD_RS7_13 taillightRBulbs_a inside taillightL)."""
    fam = _secondary_family(part)
    return "lr" if fam in ("l", "r") else fam


def _snap_tri_components(tri_pts: np.ndarray) -> list[list[int]]:
    n = len(tri_pts)
    if not n:
        return []
    q = np.rint(tri_pts / _VORONOI_SNAP).astype(np.int64)
    parent = list(range(n))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[tuple[int, int, int], int] = {}
    for ti, tri in enumerate(q.tolist()):
        for pt in tri:
            k = (pt[0], pt[1], pt[2])
            other = seen.setdefault(k, ti)
            ra, rb = root(ti), root(other)
            if ra != rb:
                parent[ra] = rb
    groups: dict[int, list[int]] = defaultdict(list)
    for ti in range(n):
        groups[root(ti)].append(ti)
    return list(groups.values())


def _merge_overlapping_boxes(boxes: list[tuple[np.ndarray, np.ndarray]], keys: list[str]) -> list[list[int]]:
    """Transitively merge components sharing `key` whose 3D AABBs intersect."""
    n = len(boxes)
    parent = list(range(n))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    by_key: dict[str, list[int]] = defaultdict(list)
    for i, key in enumerate(keys):
        by_key[key].append(i)
    for idxs in by_key.values():
        m = len(idxs)
        for a in range(m):
            ia = idxs[a]
            lo_a, hi_a = boxes[ia]
            for b in range(a + 1, m):
                ib = idxs[b]
                lo_b, hi_b = boxes[ib]
                if ((lo_a <= hi_b) & (lo_b <= hi_a)).all():
                    ra, rb = root(ia), root(ib)
                    if ra != rb:
                        parent[ra] = rb
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        groups[root(i)].append(i)
    return list(groups.values())


def _panel_tri_geom(tris: np.ndarray) -> tuple:
    lo = tris.min(axis=1)
    hi = tris.max(axis=1)
    ax, ay, az = tris[:, 0, 0], tris[:, 0, 1], tris[:, 0, 2]
    bx, by, bz = tris[:, 1, 0], tris[:, 1, 1], tris[:, 1, 2]
    cx, cy, cz = tris[:, 2, 0], tris[:, 2, 1], tris[:, 2, 2]
    edges = (bx - ax, by - ay, bz - az, cx - ax, cy - ay, cz - az)
    return lo, hi, (ax, ay, az, bx, by, bz, cx, cy, cz), edges


def _assembly_points_and_areas(tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    pts = np.ascontiguousarray(tris.mean(axis=1), dtype=np.float64)
    areas = 0.5 * np.linalg.norm(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]), axis=1)
    return pts, np.ascontiguousarray(areas, dtype=np.float64)


def _eval_points_to_subset(pts: np.ndarray, geom: tuple, cand: np.ndarray) -> np.ndarray:
    _, _, corners, edges = geom
    n_pts = len(pts)
    n_c = len(cand)
    if not n_pts or not n_c:
        return np.full(n_pts, np.inf, dtype=np.float64)
    ax_c, ay_c, az_c, bx_c, by_c, bz_c, cx_c, cy_c, cz_c = (arr[cand] for arr in corners)
    ed_c = tuple(arr[cand] for arr in edges)
    out = np.full(n_pts, np.inf, dtype=np.float64)
    step = max(1, _VORONOI_CHUNK_PAIRS // n_c)
    for s0 in range(0, n_pts, step):
        s1 = min(n_pts, s0 + step)
        m = s1 - s0
        px = np.repeat(pts[s0:s1, 0], n_c)
        py = np.repeat(pts[s0:s1, 1], n_c)
        pz = np.repeat(pts[s0:s1, 2], n_c)
        d2 = _closest(
            (px, py, pz),
            np.tile(ax_c, m),
            np.tile(ay_c, m),
            np.tile(az_c, m),
            np.tile(bx_c, m),
            np.tile(by_c, m),
            np.tile(bz_c, m),
            np.tile(cx_c, m),
            np.tile(cy_c, m),
            np.tile(cz_c, m),
            edges=tuple(np.tile(e, m) for e in ed_c),
        )[0].reshape(m, n_c)
        out[s0:s1] = d2.min(axis=1)
    return out


def _nearest_panel_voronoi(
    pts: np.ndarray,
    candidates: dict[str, tuple],
    weights: np.ndarray | None = None,
) -> str | None:
    """Exact strict-Voronoi nearest exterior panel for a lamp assembly's triangles.

    Votes are weighted by triangle surface area (tessellation-invariant surface
    integral over the lamp assembly), falling back to equal per-triangle weight
    only if all triangles have zero area.
    """
    if not len(pts) or not candidates:
        return None
    p_lo = pts.min(axis=0)
    p_hi = pts.max(axis=0)
    p_mid = pts.mean(axis=0)
    names = list(candidates)
    best_d2 = np.full(len(pts), np.inf, dtype=np.float64)
    panel_d2: dict[str, np.ndarray] = {}
    # Seed tight upper bounds from the closest 8 AABB triangles per candidate panel.
    for name in names:
        lo, hi, _, _ = candidates[name]
        dx = np.maximum(np.maximum(lo[:, 0] - p_mid[0], 0.0), p_mid[0] - hi[:, 0])
        dy = np.maximum(np.maximum(lo[:, 1] - p_mid[1], 0.0), p_mid[1] - hi[:, 1])
        dz = np.maximum(np.maximum(lo[:, 2] - p_mid[2], 0.0), p_mid[2] - hi[:, 2])
        mid_d2 = dx * dx + dy * dy + dz * dz
        k = min(8, len(lo))
        near = np.argpartition(mid_d2, k - 1)[:k]
        d2 = _eval_points_to_subset(pts, candidates[name], near)
        panel_d2[name] = d2
        best_d2 = np.minimum(best_d2, d2)
    # Exact check against every triangle whose AABB could beat the current global bound.
    for name in names:
        lo, hi, _, _ = candidates[name]
        cap = float(best_d2.max()) * _VORONOI_REL_GUARD + _VORONOI_ABS_GUARD
        dx = np.maximum(np.maximum(lo[:, 0] - p_hi[0], 0.0), p_lo[0] - hi[:, 0])
        dy = np.maximum(np.maximum(lo[:, 1] - p_hi[1], 0.0), p_lo[1] - hi[:, 1])
        dz = np.maximum(np.maximum(lo[:, 2] - p_hi[2], 0.0), p_lo[2] - hi[:, 2])
        cand = np.flatnonzero(dx * dx + dy * dy + dz * dz <= cap)
        if not len(cand):
            continue
        d2 = np.minimum(panel_d2[name], _eval_points_to_subset(pts, candidates[name], cand))
        panel_d2[name] = d2
        best_d2 = np.minimum(best_d2, d2)
    stacked = np.vstack([panel_d2[name] for name in names])
    winners = np.argmin(stacked, axis=0)
    w = weights if (weights is not None and float(weights.sum()) > 0.0) else np.ones(len(pts), dtype=np.float64)
    present = sorted(set(winners.tolist()))
    best_idx = max(
        present,
        key=lambda idx: (float(w[winners == idx].sum()), -float(np.median(stacked[idx, winners == idx]))),
    )
    return names[best_idx]


def _extract_sub_pool(pool, tri_idx: np.ndarray) -> tuple[object, np.ndarray]:
    used, inv = np.unique(tri_idx.ravel(), return_inverse=True)
    if isinstance(pool, _MeshPool):
        arrays = tuple(ch[used] for ch in carbin.pool_arrays(pool)[:4])
        return _MeshPool((*arrays, None), pool.numpy_uv[used]), inv
    return [pool[i] for i in used.tolist()], inv


def _sub_with_indices(sub, indices: list[int]):
    return replace(sub, indices=indices)


class _LightPanelTracker:
    """Route FH4 auxiliary PrimaryLights and split SecondaryLights to their owning panels.

    Uses Forza skeleton bones first (e.g. boneTrunk -> taillight_trunk, boneHood -> hooda),
    then exact strict-Voronoi Euclidean point-to-triangle proximity across atomic lamp
    assemblies at the finest LOD, propagating ownership consistently to coarser LODs.
    """

    def __init__(self, *, has_clips: bool, hubs=(), skeleton=None):
        self.has_clips = has_clips
        self.skeleton = skeleton
        self.axle_mid_z = 0.5 * (min(h[2] for h in hubs) + max(h[2] for h in hubs)) if hubs else None
        self.trunk_bones: set[str] = set()
        self.hood_bones: set[str] = set()
        self.primary_subs: dict[int, tuple[str, tuple[str, ...]]] = {}  # id(sub) -> (part, bone_chain)
        self.secondary_subs: dict[int, tuple[str, tuple[str, ...]]] = {}  # id(sub) -> (part, bone_chain)

    def record(self, kind: str, ext_name: str, part: str, model, mesh, subs: list) -> None:
        if not subs:
            return
        chain = _mesh_bone_chain(model, mesh, skeleton=self.skeleton)
        bone_low = chain[0]
        if ext_name == "trunk" and bone_low not in _ROOT_BONES:
            self.trunk_bones.add(bone_low)
        elif ext_name == "hooda" and bone_low not in _ROOT_BONES:
            self.hood_bones.add(bone_low)
        if kind == "SecondaryLights" and ext_name == "taillight":
            for sub in subs:
                self.secondary_subs[id(sub)] = (part, chain)
        elif kind == "PrimaryLights" and ext_name == "body":
            mesh_name = getattr(mesh, "name", None)
            if isinstance(mesh_name, str):
                mesh_low = mesh_name.casefold()
                if "|" in mesh_low and "_label" in mesh_low and part in ("glassl", "glassr"):
                    return
            for sub in subs:
                self.primary_subs[id(sub)] = (part, chain)

    def bind(self, sections: dict[str, carbin.Section]) -> None:
        if not self.primary_subs and not self.secondary_subs:
            return
        excluded = set(self.primary_subs) | set(self.secondary_subs)
        ref_geoms = self._reference_geoms(sections, excluded)
        moves: list[tuple[str, object, np.ndarray, str]] = []  # (src_name, sub, tri_idx, dst_name)
        if self.secondary_subs and "taillight" in sections:
            moves.extend(self._plan_secondary(sections, ref_geoms))
        if self.primary_subs and "body" in sections:
            moves.extend(self._plan_primary(sections, ref_geoms))
        if moves:
            self._apply_moves(sections, moves)

    @staticmethod
    def _reference_geoms(sections: dict[str, carbin.Section], excluded: set[int]) -> dict[str, tuple]:
        want = ("bumperFa", "bumperRa", "trunk", "hooda", "headlightL", "headlightR", "glassR", "body")
        finest = min(
            (
                sub.lod
                for name, sec in sections.items()
                if name not in ("wheel", "rear_wheel", "interior", "steering_wheel")
                for sub in getattr(sec, "subsections", ())
                if getattr(sub, "lod", 0) > 0
            ),
            default=None,
        )
        if finest is None:
            return {}
        geoms: dict[str, tuple] = {}
        for name in want:
            sec = sections.get(name)
            if sec is None:
                continue
            chunks = []
            for sub in sec.subsections:
                if sub.lod != finest or id(sub) in excluded:
                    continue
                t_arr = sub.tri_array()
                if not len(t_arr):
                    continue
                xyz = carbin.pool_arrays(sec.vertices_for(sub))[0]
                chunks.append(xyz[t_arr])
            if chunks:
                arr = np.concatenate(chunks, axis=0).astype(np.float64)
                geoms[name] = _panel_tri_geom(arr)
        return geoms

    def _plan_secondary(self, sections: dict[str, carbin.Section], ref_geoms: dict[str, tuple]) -> list[tuple]:
        sec = sections["taillight"]
        has_trunk = "trunk" in sections
        trunk_bone_set = self.trunk_bones | _TRUNK_LIGHT_BONES
        moves: list[tuple] = []
        rem_subs = []
        bone_trunk_subs = []
        for sub in sec.subsections:
            meta = self.secondary_subs.get(id(sub))
            if meta is None:
                continue
            part, chain = meta
            if has_trunk and any(b not in _ROOT_BONES and b in trunk_bone_set for b in chain):
                t_arr = sub.tri_array()
                if len(t_arr):
                    moves.append(("taillight", sub, t_arr, "taillight_trunk"))
                    bone_trunk_subs.append((sub, part))
            else:
                rem_subs.append((sub, part))
        if not rem_subs:
            return moves
        cands = {k: ref_geoms[k] for k in ("trunk", "bumperRa", "body", "glassR") if k in ref_geoms}
        target_map = {
            "trunk": "taillight_trunk",
            "bumperRa": "taillight_bumperR",
            "body": "taillight_body",
            "glassR": "taillight_body",
        }
        if not cands:
            for sub, _ in rem_subs:
                t_arr = sub.tri_array()
                if len(t_arr):
                    moves.append(("taillight", sub, t_arr, "taillight_body"))
            return moves
        extra_anchors = self._fixed_anchors(sec, bone_trunk_subs, _secondary_merge_family, "taillight_trunk")
        moves.extend(
            self._route_by_voronoi(
                "taillight",
                sec,
                rem_subs,
                cands,
                family_fn=_secondary_merge_family,
                target_fn=lambda winner, _box, _idx: target_map[winner],
                extra_anchors=extra_anchors,
            )
        )
        return moves

    @staticmethod
    def _fixed_anchors(sec: carbin.Section, sub_list: list[tuple[object, str]], family_fn, target: str) -> list[tuple]:
        if not sub_list:
            return []
        finest = min(sub.lod for sub, _ in sub_list)
        anchors: list[tuple] = []
        for sub, part in sub_list:
            if sub.lod != finest:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            xyz = carbin.pool_arrays(sec.vertices_for(sub))[0]
            tri_pts = xyz[t_arr]
            fam = family_fn(part)
            for idxs in _snap_tri_components(tri_pts):
                flat = tri_pts[idxs].reshape(-1, 3)
                anchors.append((fam, flat.min(axis=0), flat.max(axis=0), flat.mean(axis=0), target))
        return anchors

    def _direct_primary_moves(
        self, sec: carbin.Section, sub, part: str, chain: tuple[str, ...], sections: dict[str, carbin.Section]
    ) -> list[tuple] | None:
        t_arr = sub.tri_array()
        if not len(t_arr):
            return []
        bone_low = chain[0]
        if not self.has_clips and part in _UNSIDED_HEADLIGHT_PARTS:
            xyz = carbin.pool_arrays(sec.vertices_for(sub))[0]
            left = xyz[t_arr, 0].mean(axis=1) < 0.0
            out = []
            if left.any():
                out.append(("body", sub, t_arr[left], "headlightL"))
            if (~left).any():
                out.append(("body", sub, t_arr[~left], "headlightR"))
            return out
        if bone_low == "boneroof" or "roof" in part:
            return []
        if "hooda" in sections and any(b not in _ROOT_BONES and b in self.hood_bones for b in chain):
            return [("body", sub, t_arr, "hooda")]
        if bone_low.startswith("bonebumperf") and "bumperFa" in sections:
            return [("body", sub, t_arr, "bumperFa")]
        return None

    def _plan_primary(self, sections: dict[str, carbin.Section], ref_geoms: dict[str, tuple]) -> list[tuple]:
        sec = sections["body"]
        moves: list[tuple] = []
        rem_subs = []
        for sub in sec.subsections:
            meta = self.primary_subs.get(id(sub))
            if meta is None:
                continue
            part, bone = meta
            direct = self._direct_primary_moves(sec, sub, part, bone, sections)
            if direct is not None:
                moves.extend(direct)
            else:
                rem_subs.append((sub, part))
        if not rem_subs:
            return moves
        cand_names = ["bumperFa", "hooda", "body", *(() if self.has_clips else ("headlightL", "headlightR"))]
        cands = {k: ref_geoms[k] for k in cand_names if k in ref_geoms}
        if not cands:
            return moves
        body_groups: list[tuple[np.ndarray, np.ndarray]] = []
        mid_z = (
            self.axle_mid_z
            if self.axle_mid_z is not None
            else (
                0.5 * float(ref_geoms["body"][0][:, 2].min() + ref_geoms["body"][1][:, 2].max())
                if "body" in ref_geoms
                else 0.0
            )
        )

        def _primary_target(winner: str, box: tuple[np.ndarray, np.ndarray], _idx: int) -> str:
            if winner != "body":
                return winner
            # Rear-half work/cab lights inside PrimaryLights (e.g. TG_TrackTor_18,
            # Forza +z rearward past wheelbase midpoint) belong to chassis 38, never front 37.
            lo, hi = box
            if 0.5 * float(lo[2] + hi[2]) >= mid_z:
                return "body"
            # Mirror X into positive half-space so symmetric L/R body-mounted front lamps
            # (e.g. grille fog pairs) share one frontlight_body_* section (fixed to role
            # 37/38 in host.section_rule) while distinct longitudinal assemblies stay separate.
            min_x = 0.0 if lo[0] < 0.0 < hi[0] else min(abs(lo[0]), abs(hi[0]))
            mlo = np.array([min_x, lo[1], lo[2]])
            mhi = np.array([max(abs(lo[0]), abs(hi[0])), hi[1], hi[2]])
            for gi, (glo, ghi) in enumerate(body_groups):
                if ((mlo <= ghi) & (glo <= mhi)).all():
                    body_groups[gi] = (np.minimum(glo, mlo), np.maximum(ghi, mhi))
                    return f"frontlight_body_{gi}"
            gi = len(body_groups)
            body_groups.append((mlo, mhi))
            return f"frontlight_body_{gi}"

        moves.extend(
            self._route_by_voronoi(
                "body",
                sec,
                rem_subs,
                cands,
                family_fn=lambda _p: "all",
                target_fn=_primary_target,
            )
        )
        return moves

    @staticmethod
    def _route_by_voronoi(
        src_name: str,
        sec: carbin.Section,
        sub_list: list[tuple[object, str]],
        cands: dict[str, tuple],
        *,
        family_fn,
        target_fn,
        extra_anchors: list[tuple] = (),
    ) -> list[tuple]:
        finest = min(sub.lod for sub, _ in sub_list)
        finest_comps = []  # (sub, fam, tri_idx, pts_tri, lo, hi, cent)
        for sub, part in sub_list:
            if sub.lod != finest:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            xyz = carbin.pool_arrays(sec.vertices_for(sub))[0]
            tri_pts = xyz[t_arr]
            fam = family_fn(part)
            for idxs in _snap_tri_components(tri_pts):
                ctris = t_arr[idxs]
                cpts = tri_pts[idxs]
                flat = cpts.reshape(-1, 3)
                finest_comps.append((sub, fam, ctris, cpts, flat.min(axis=0), flat.max(axis=0), flat.mean(axis=0)))
        if not finest_comps and not extra_anchors:
            return []
        groups = _merge_overlapping_boxes([(c[4], c[5]) for c in finest_comps], [c[1] for c in finest_comps])
        anchors: list[tuple[str, np.ndarray, np.ndarray, np.ndarray, str]] = list(extra_anchors)
        sub_targets: dict[tuple[int, str], list[np.ndarray]] = defaultdict(list)
        sub_objs: dict[int, object] = {}
        for gi, members in enumerate(groups):
            g_tris = np.concatenate([finest_comps[m][3] for m in members], axis=0)
            g_lo = np.min([finest_comps[m][4] for m in members], axis=0)
            g_hi = np.max([finest_comps[m][5] for m in members], axis=0)
            pts, areas = _assembly_points_and_areas(g_tris)
            winner = _nearest_panel_voronoi(pts, cands, areas) or "body"
            target = target_fn(winner, (g_lo, g_hi), gi)
            fam = finest_comps[members[0]][1]
            anchors.append((fam, g_lo, g_hi, g_tris.reshape(-1, 3).mean(axis=0), target))
            for m in members:
                sub = finest_comps[m][0]
                sub_objs[id(sub)] = sub
                sub_targets[(id(sub), target)].append(finest_comps[m][2])

        # Propagate finest-LOD assembly ownership to coarser LODs (preferring largest
        # 3D AABB intersection volume among overlapping anchors, else nearest centroid).
        for sub, part in sub_list:
            if sub.lod == finest:
                continue
            t_arr = sub.tri_array()
            if not len(t_arr):
                continue
            xyz = carbin.pool_arrays(sec.vertices_for(sub))[0]
            tri_pts = xyz[t_arr]
            fam = family_fn(part)
            same_fam = [a for a in anchors if a[0] == fam]
            pool = same_fam or anchors
            sub_objs[id(sub)] = sub
            for idxs in _snap_tri_components(tri_pts):
                ctris = t_arr[idxs]
                flat = tri_pts[idxs].reshape(-1, 3)
                lo, hi, cent = flat.min(axis=0), flat.max(axis=0), flat.mean(axis=0)
                overlapping = [a for a in pool if ((lo <= a[2]) & (a[1] <= hi)).all()]
                if overlapping:
                    best = max(
                        overlapping,
                        key=lambda a: (
                            float(np.prod(np.maximum(np.minimum(hi, a[2]) - np.maximum(lo, a[1]), 0.0))),
                            -float(np.linalg.norm(cent - a[3])),
                        ),
                    )
                else:
                    best = min(pool, key=lambda a: float(np.linalg.norm(cent - a[3])))
                sub_targets[(id(sub), best[4])].append(ctris)

        moves: list[tuple] = []
        for (sid, target), chunks in sub_targets.items():
            merged = chunks[0] if len(chunks) == 1 else np.concatenate(chunks, axis=0)
            moves.append((src_name, sub_objs[sid], merged, target))
        return moves

    @staticmethod
    def _init_dst_state(sections: dict[str, carbin.Section], dst_chunks: dict, name: str):
        state = dst_chunks.get(name)
        if state is not None:
            return state
        sec = sections.get(name)
        lod_v, lod0_v = _VertexChunks(), _VertexChunks()
        subs = []
        if sec is not None:
            if len(sec.lod_vertices):
                lod_v.extend(sec.lod_vertices)
            if len(sec.lod0_vertices):
                lod0_v.extend(sec.lod0_vertices)
            subs = list(sec.subsections)
        state = (lod_v, lod0_v, subs)
        dst_chunks[name] = state
        return state

    @staticmethod
    def _commit_dst_chunks(sections: dict[str, carbin.Section], dst_chunks: dict, removed_by_src: dict) -> None:
        for src_name, removed_ids in removed_by_src.items():
            if src_name in dst_chunks:
                lod_v, lod0_v, dst_subs = dst_chunks[src_name]
                dst_chunks[src_name] = (lod_v, lod0_v, [s for s in dst_subs if id(s) not in removed_ids])
            else:
                src_sec = sections[src_name]
                src_sec.subsections = [s for s in src_sec.subsections if id(s) not in removed_ids]
                if not src_sec.subsections and src_name == "taillight":
                    del sections[src_name]
        zero = (0.0, 0.0, 0.0)
        for dst_name, (lod_v, lod0_v, dst_subs) in dst_chunks.items():
            if not dst_subs and dst_name == "taillight":
                sections.pop(dst_name, None)
                continue
            sec = sections.get(dst_name)
            if sec is None:
                sec = carbin.Section(dst_name, zero, zero, zero, lod_v, lod0_v)
                sections[dst_name] = sec
            else:
                sec.lod_vertices = lod_v
                sec.lod0_vertices = lod0_v
            sec.subsections = dst_subs
            _finish_sections((sec,))

    @classmethod
    def _apply_moves(cls, sections: dict[str, carbin.Section], moves: list[tuple]) -> None:
        by_src_sub: dict[tuple[str, int], list[tuple[object, np.ndarray, str]]] = defaultdict(list)
        for src_name, sub, tri_idx, dst_name in moves:
            by_src_sub[(src_name, id(sub))].append((sub, tri_idx, dst_name))
        dst_chunks: dict[str, tuple[_VertexChunks, _VertexChunks, list]] = {}
        removed_by_src: dict[str, set[int]] = defaultdict(set)
        for (src_name, sid), entries in by_src_sub.items():
            if len(entries) == 1 and entries[0][2] == src_name:
                continue
            src_pool = sections[src_name].vertices_for(entries[0][0])
            removed_by_src[src_name].add(sid)
            for sub, tri_idx, dst_name in entries:
                lod_v, lod0_v, dst_subs = cls._init_dst_state(sections, dst_chunks, dst_name)
                pool = lod_v if sub.lod else lod0_v
                sub_verts, inv = _extract_sub_pool(src_pool, tri_idx)
                offset = len(pool)
                pool.extend(sub_verts)
                dst_subs.append(_sub_with_indices(sub, (inv + offset).tolist()))
        cls._commit_dst_chunks(sections, dst_chunks, removed_by_src)


def _collect_model_backing(backing, sections, kind, model, mask, backing_section, first, first_fs):
    fs_sec = sections.get(fh4_backing.INNER_BACKING_SECTION)
    if kind == "Fenders" and fs_sec is not None and len(fs_sec.subsections) > first_fs:
        backing.extend(
            fh4_backing.collect(kind, model, mask, sections.get(backing_section), first, extra=((fs_sec, first_fs),))
        )
    else:
        backing.extend(fh4_backing.collect(kind, model, mask, sections.get(backing_section), first))


def read_parts(
    lib,
    scene,
    tyres,
    spec,
    sheets,
    sections,
    cabin,
    pivots,
    *,
    has_clips,
    hidden,
    inputs,
    backing=None,
    archive=None,
    door_panes=None,
    door_bones=None,
    forzavista=None,
    aero=None,
):
    displays, deferred_cockpit, backing = [], [], ([] if backing is None else backing)
    hubs = [(m.transform[3][0], 0, -m.transform[3][2]) for m in scene.part_wheels.models]
    skeleton = _load_archive_skeleton(archive)
    root_lids, light_panels = (
        RootLidTracker(archive),
        _LightPanelTracker(has_clips=has_clips, hubs=hubs, skeleton=skeleton),
    )
    parts = list(models(lib, scene, tyres, spec, hidden=hidden))
    fh4_forzavista.collect(lib, parts, forzavista)
    panes = inner_panes(parts)
    inner_backing = fh4_backing.plan_stationary_inner_backing(parts, panes)
    panels, inserts, bindings = _window_panels(parts, panes, archive, door_panes, door_bones)
    pivots.update(dial_bindings(parts, inputs))
    routes = _plan_badges(lib, sheets, parts, panes)
    driver_meshes, shared = _DriverMeshes(cabin, sheets.cabin_routes, sheets.cabin_emboss), _shared_rim(scene, tyres)
    parts.reverse()
    while parts:
        kind, model, mask, shift, rear = parts.pop()
        assembly = fh4_forzavista.model_assembly(model)
        backing_section = PANELS[kind.casefold()] if kind in fh4_backing.BUMPER_ROLES else "body"
        first, first_fs = (
            len(getattr(sections.get(backing_section), "subsections", ())),
            len(getattr(sections.get(fh4_backing.INNER_BACKING_SECTION), "subsections", ())),
        )
        _fork_rear_wheel(sections, shared=shared, kind=kind)
        for mesh, part, mat, lods, driver in selected_meshes(kind, model, mask, panes):
            name = "rear_wheel" if rear else section_for_mesh(kind, part, model, mesh, pivots, articulated=has_clips)
            tech, lods, driver, deferred, route, drv_tech = _view_roles(
                kind, part, mesh, mat, lods, driver, inserts, sheets, routes, model=model
            )
            name = _window_section_name(kind, part, mat, name, tech, panels)
            if deferred:
                # Emit after exterior draws so exterior swatch cell indices stay byte-identical.
                deferred_cockpit.append((kind, part, mat, name, deferred, model, mesh, shift))
            if not tech or tech.startswith("blur"):
                continue
            banner_sheet = (
                _banner_sheets(sheets).get((id(model), id(mesh))) if driver and tech == INTERIOR_BANNER else None
            )
            if tech == INTERIOR_BANNER and banner_sheet is None:
                continue
            # Save UV0 before the sheet maps it to a generic interior swatch.
            # Admit stock Gauges and rigid chassis-root Dash display draws (#935 Part 8A).
            digital = (
                driver
                and mat.params.shader_name.lower() in _DIGITAL_SHADERS
                and (kind == "Gauges" or (kind == "Dash" and _fixed_dash_display(model, mesh, name)))
            )
            face = sheets.private_gauge
            private = (
                face is not None
                and mesh is face.mesh
                and driver
                and kind == "Gauges"
                and drv_tech == "interior"
                and lods == [1]
            )
            alpha_cells, alpha_sheets = _dial_alpha_maps(sheets)
            need_decode = (
                digital
                or private
                or banner_sheet is not None
                or (driver and ((id(model), id(mesh)) in alpha_cells or (id(model), id(mesh)) in alpha_sheets))
            )
            decoded = decode(model, mesh, shift) if need_decode else None
            # Exterior decals and promoted bare-metal chrome draws read UV1 or
            # CHROME_UV. Reuse chrome's unused UV0 placeholder unless this draw
            # also needs a real swatch in the driver view.
            xyz, vertices, indices, badge = mesh_data(
                model,
                mesh,
                mat,
                part,
                shift,
                sheets,
                lamp_lens=tech == "detail_glass_fh4",
                lamp=fm.classify(tech) == (fm.TEXTURED, fm.LIGHTS),
                chrome=(drv_tech != tech and not driver)
                or (route is not None and not driver)
                or (not lods and driver and id(mesh) in sheets.cabin_routes)
                or tech == fm.CABIN_BADGES
                or tech in fh4_emboss.EMBOSS_MATERIALS
                or tech == INTERIOR_BANNER,
                decoded=decoded,
            )
            if not len(indices) or (kind == "Dash" and detached_dash(xyz, indices, hubs)):
                continue
            if badge:
                tech = drv_tech = "cockpit_badge"
            dial = (
                face.vertex_uv(mesh, model.uvs[0][decoded[2] : decoded[2] + len(xyz)], indices)
                if private and indices is decoded[3] and len(xyz) == len(decoded[0])
                else None
            )
            origin = _door_origin(bindings, door_bones, kind, model, mesh, part, mat, dial=dial, skeleton=skeleton)
            ext_name = (
                fh4_aero.section_for_bone(aero, model, mesh) or name
                if lods and not rear and kind not in ("Wheels", "TireCompound", "Brakes")
                else name
            )
            if tech.startswith("indicator_") and "|" in mesh.name:
                added = _add_indicators(
                    sections,
                    ext_name,
                    lods,
                    xyz,
                    vertices,
                    indices,
                    origin,
                    fender=_is_fender_draw(
                        kind, ext_name, model, mesh, part, mat, origin=origin, dial=dial, aero=aero, skeleton=skeleton
                    ),
                    assembly=assembly,
                )
                light_panels.record(kind, ext_name, part, model, mesh, added)
                continue
            lid_bind, root_ext = _emit_exterior_lods(
                sections,
                root_lids,
                light_panels,
                kind=kind,
                ext_name=ext_name,
                tech=tech,
                vertices=vertices,
                indices=indices,
                lods=lods,
                model=model,
                mesh=mesh,
                part=part,
                mat=mat,
                spec=spec,
                route=route,
                aero=aero,
                assembly=assembly,
                origin=origin,
                dial=dial,
                skeleton=skeleton,
                inner_backing=inner_backing,
            )
            if driver and kind == "Dash" and part in inputs and part in pivots:
                _add_mesh(cabin, part + "_min", 0, drv_tech, vertices, indices)
                continue
            if driver:
                _emit_driver_mesh(
                    driver_meshes,
                    cabin,
                    displays,
                    kind=kind,
                    part=part,
                    mat=mat,
                    name=name,
                    tech=drv_tech,
                    model=model,
                    mesh=mesh,
                    xyz=xyz,
                    vertices=vertices,
                    indices=indices,
                    decoded=decoded,
                    sheets=sheets,
                    origin=origin,
                    dial=dial,
                    lid_bind=lid_bind,
                    root_ext=root_ext,
                    digital=digital,
                    banner_sheet=banner_sheet,
                )
        _collect_model_backing(backing, sections, kind, model, mask, backing_section, first, first_fs)
    _emit_deferred_cockpit(deferred_cockpit, driver_meshes, sheets, hubs, bindings, door_bones, skeleton=skeleton)
    driver_meshes.finish()
    _finish_sections((*sections.values(), *cabin.values()))
    root_lids.bind(sections)
    driver_meshes.sync_root_lids(sections)
    light_panels.bind(sections)
    return displays
