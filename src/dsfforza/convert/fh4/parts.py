"""Assemble stock models into exterior and driver sections."""

from __future__ import annotations

from bisect import bisect_right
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
from dsfforza.convert.fh4_dials import DialSection, GaugeCover
from dsfforza.formats import carbin

from .clips import dial_bindings
from .lids import LidSection, RootLidTracker, _lid_bind
from .materials import (
    COCKPIT,
    EXTERIOR,
    INTERIOR_BANNER,
    PANELS,
    SIZE,
    WINDSCREEN_LIVERY,
    _mesh_role,
    inner_panes,
    pane_position,
    part_type,
)
from .mesh import _MeshPool, decode, indicator_faces, mesh_data, section_for_mesh
from .scene import stock
from .selection import DRIVER_PANELS, driver_binding, insert_panels, selected_meshes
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


def _add_indicators(sections, name, lods, xyz, vertices, indices, origin):
    channels = carbin.pool_arrays(vertices)[:4]
    for side, used, local in indicator_faces(xyz, indices):
        arrays = tuple(channel[used] for channel in channels)
        subset = _MeshPool((*arrays, None), vertices.numpy_uv[used])
        for lod in lods:
            _add_mesh(sections, name, lod, side, subset, local, origin=origin)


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


def _door_origin(bindings, door_bones, kind, model, mesh, part, mat, *, dial=None):
    if dial is not None:
        return None
    if door_bones is not None:
        return fh4_doors.door_origin(bindings, kind, model, mesh, part, mat)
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


def _emit_deferred_cockpit(deferred_cockpit, driver_meshes, sheets, hubs, bindings, door_bones):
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
        origin = _door_origin(bindings, door_bones, kind, model, mesh, part, mat)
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
    tech, exterior, deferred = _mesh_role(kind, part, mesh, mat, lods, driver, inserts, sheets, model=model)
    # Badge routes override DCC names independently in each view.
    route = routes.get(id(mesh))
    cockpit = tech if deferred else None
    if not tech and driver and id(mesh) in sheets.cabin_routes:
        # A badge may have an otherwise suppressed slot (gls_clear).
        return fm.CABIN_BADGES, [], True, None, None
    if (
        not tech
        and driver
        and isinstance(sheets.cabin_emboss, fh4_emboss.CabinEmbossPlan)
        and (emb := sheets.cabin_emboss.routes.get(id(mesh)))
    ):
        return (fh4_emboss.EMBOSS_CUTOUT if emb.is_cutout else fh4_emboss.EMBOSS_OPAQUE), [], True, None, None
    if deferred or not tech:
        tech = route.material if route is not None else None
        exterior, driver = lods, False
    return tech, exterior, driver, cockpit, route


def _emit_exterior_lods(
    sections,
    root_lids,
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
):
    ext_tech, ext_vertices = _exterior_draw(tech, vertices, route)
    ext_name, exhaust = _exhaust_binding(kind, ext_name, model, mesh, mat, spec)
    lid_bind = _lid_bind(kind, ext_name, ext_tech, model, mesh, part=part, aero=aero) if lods else None
    for lod in lods:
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
            origin=origin,
            dial=dial,
        )
    if lods:
        subs = sections[ext_name].subsections
        ext_idx = len(subs) - len(lods)
        root_lids.record(
            kind,
            ext_name,
            ext_tech,
            model,
            mesh,
            part,
            lid_bind,
            subs[ext_idx:],
        )
        root_ext = (ext_name, ext_idx) if lid_bind is None and kind.casefold() in ("hood", "trunk") else None
        return lid_bind, root_ext
    return lid_bind, None


def _window_section_name(kind, part, mat, name, tech, panels):
    if panels and kind in ("Windows", "InteriorWindows") and tech == "window":
        return panels.get(pane_position(part, mat.params.shader_name), name)
    if kind == "Windows" and pane_position(part, mat.params.shader_name) == "glassf" and tech == "frontwindow":
        return "glassF"
    return name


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
    displays = []
    deferred_cockpit = []
    root_lids = RootLidTracker(archive)
    backing = [] if backing is None else backing
    hubs = [(m.transform[3][0], 0, -m.transform[3][2]) for m in scene.part_wheels.models]
    parts = list(models(lib, scene, tyres, spec, hidden=hidden))
    fh4_forzavista.collect(lib, parts, forzavista)
    panes = inner_panes(parts)
    panels, inserts, bindings = _window_panels(parts, panes, archive, door_panes, door_bones)
    pivots.update(dial_bindings(parts, inputs))
    routes = _plan_badges(lib, sheets, parts, panes)
    driver_meshes = _DriverMeshes(cabin, sheets.cabin_routes, sheets.cabin_emboss)
    shared = _shared_rim(scene, tyres)
    parts.reverse()
    while parts:
        kind, model, mask, shift, rear = parts.pop()
        assembly = fh4_forzavista.model_assembly(model)
        backing_section = PANELS[kind.casefold()] if kind in fh4_backing.BUMPER_ROLES else "body"
        first = len(getattr(sections.get(backing_section), "subsections", ()))
        _fork_rear_wheel(sections, shared=shared, kind=kind)
        for mesh, part, mat, lods, driver in selected_meshes(kind, model, mask, panes):
            name = "rear_wheel" if rear else section_for_mesh(kind, part, model, mesh, pivots, articulated=has_clips)
            tech, lods, driver, deferred, route = _view_roles(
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
                and tech == "interior"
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
            # Exterior decals read UV1. Reuse chrome's unused UV0 placeholder
            # unless this draw also needs a real swatch in the driver view.
            xyz, vertices, indices, badge = mesh_data(
                model,
                mesh,
                mat,
                part,
                shift,
                sheets,
                lamp_lens=tech == "detail_glass_fh4",
                lamp=fm.classify(tech) == (fm.TEXTURED, fm.LIGHTS),
                chrome=(route is not None and not driver)
                or (not lods and driver and id(mesh) in sheets.cabin_routes)
                or tech == fm.CABIN_BADGES
                or tech in fh4_emboss.EMBOSS_MATERIALS
                or tech == INTERIOR_BANNER,
                decoded=decoded,
            )
            if not len(indices) or (kind == "Dash" and detached_dash(xyz, indices, hubs)):
                continue
            if badge:
                tech = "cockpit_badge"
            dial = (
                face.vertex_uv(mesh, model.uvs[0][decoded[2] : decoded[2] + len(xyz)], indices)
                if private and indices is decoded[3] and len(xyz) == len(decoded[0])
                else None
            )
            origin = _door_origin(bindings, door_bones, kind, model, mesh, part, mat, dial=dial)
            ext_name = (
                fh4_aero.section_for_bone(aero, model, mesh) or name
                if lods and not rear and kind not in ("Wheels", "TireCompound", "Brakes")
                else name
            )
            if tech.startswith("indicator_") and "|" in mesh.name:
                _add_indicators(sections, ext_name, lods, xyz, vertices, indices, origin)
                continue
            lid_bind, root_ext = _emit_exterior_lods(
                sections,
                root_lids,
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
            )
            if driver and kind == "Dash" and part in inputs and part in pivots:
                _add_mesh(cabin, part + "_min", 0, tech, vertices, indices)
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
                    tech=tech,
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
        backing.extend(fh4_backing.collect(kind, model, mask, sections.get(backing_section), first))
    _emit_deferred_cockpit(deferred_cockpit, driver_meshes, sheets, hubs, bindings, door_bones)
    driver_meshes.finish()
    _finish_sections((*sections.values(), *cabin.values()))
    root_lids.bind(sections)
    driver_meshes.sync_root_lids(sections)
    return displays
