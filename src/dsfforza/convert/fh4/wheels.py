"""Resolve spindles, wheel models, tyre dimensions and rake."""

from __future__ import annotations

import math
import zipfile
from collections import Counter, defaultdict
from dataclasses import replace

import numpy as np

from dsfforza.convert import fh4_paint
from dsfforza.convert.fh4_dials import DialSection
from dsfforza.convert.forza2dsf.car import CarDims, tyre_centre, tyre_size
from dsfforza.formats import carbin, panel_animation

from .materials import (
    CARPAINT_DIFFUSE_TEX_SWITCH,
    CARPAINT_STANDARD,
    CARPAINT_UNIQUE_TEX_SWITCH,
    EXTERIOR,
    bind_wheel_paint,
    decode_carpaint_wheel,
)
from .mesh import _MeshPool
from .scene import member
from .selection import exterior_lods


def spindle(name):
    # Wheel model bindings in the older scene variant use hubLF/RF/LR/RR.
    return "spindle" + name[3:] if name.startswith("hub") else name


def _placeholders(lib, scene):
    # On all four three-wheelers a dummy binding supplies a badge only.
    # The real wheel can be on either side. See research/fh4-tyres.md.
    bind_wheel_paint(getattr(lib, "ns", None))
    bindings = {spindle(m.bone_name): m for m in scene.part_wheels.models}
    hidden = set()
    for axle in ("F", "R"):
        pair = [bindings["spindle" + side + axle] for side in ("L", "R")]
        if pair[0].path == pair[1].path:
            continue
        for md in pair:
            model = lib.model(lib.read(md.path))
            names = {
                model.materials[m.material_id].name.lower().split("|")[0]
                for m in model.meshes
                if m.render_pass & 16
                and not m.render_pass & 4
                and m.material_id >= 0
                and exterior_lods(m.levels_of_detail & md.levels_of_detail)
            }
            if names and all(name.startswith("wheel_badge") for name in names):
                hidden.add(spindle(md.bone_name))
    if len(hidden) > 1:
        raise ValueError(f"Unsupported placeholder wheel layout: {sorted(hidden)}")
    return hidden


def _axle_binding(hidden, axle):
    left, right = "spindleL" + axle, "spindleR" + axle
    return (right if left in hidden else left), (left in hidden or right in hidden)


def _rotors(scene, bone):
    for md in scene.part_brakes.models if scene.part_brakes is not None else ():
        if spindle(md.bone_name) == bone and "rotor" in md.path.lower():
            yield md


def _decode_wheel_paints(ns, model, attachment) -> None:
    """Decode unoverridden zero-mask carpaint_standard wheel finishes (research/fh4-paint.md, #1240 PR 5)."""
    flags = getattr(attachment, "paint_flags", None)
    if not flags:
        return
    for mat in model.materials:
        if flags.get(mat.name) != 0 or getattr(mat, "wheel_emblem", None) is not None:
            continue
        mat_params = getattr(mat, "params", None)
        if getattr(mat_params, "shader_name", None) != CARPAINT_STANDARD:
            continue
        params = getattr(mat_params, "parameters", None)
        if not isinstance(params, dict):
            mat.wheel_carpaint = True
            if hasattr(mat, "wheel_paint"):
                delattr(mat, "wheel_paint")
            continue
        # Leave textured diffuse paint paths (cutout livery/symbol decals outside fh4_emblems) untouched.
        if (
            getattr(params.get(CARPAINT_UNIQUE_TEX_SWITCH), "value", None) is True
            or getattr(params.get(CARPAINT_DIFFUSE_TEX_SWITCH), "value", None) is True
        ):
            continue
        mat.wheel_carpaint = True
        wp = decode_carpaint_wheel(ns, mat)
        if wp is not None:
            mat.wheel_paint_pbr = wp
            mat.wheel_paint = wp.base_reflectance
        elif hasattr(mat, "wheel_paint"):
            delattr(mat, "wheel_paint")


def _wheel_models(lib, scene, source, size, hidden, *, rear, shared=False):
    ns = getattr(lib, "ns", None)
    bind_wheel_paint(ns)
    bone, single = _axle_binding(hidden, "R" if rear else "F")
    width, aspect, rim = size
    wheel = next(m for m in scene.part_wheels.models if spindle(m.bone_name) == bone)
    spindle_x = None
    if wheel.draw_groups & 1:
        model = fh4_paint.apply(lib, wheel, wheel=True)
        _decode_wheel_paints(ns, model, wheel)
        # SetWheelAndTireTransforms attaches the rotor to the rim's local
        # spindle before applying the stock track. See research/fh4-tyres.md.
        if not single:
            (spindle_x,) = (b.transform[3][0] for b in model.skeleton.bones if b.name == "spindle")
        model.set_weights(((rim - 10) / 14, (1 - width / 1000) / 0.9), 1)
        yield "Wheels", model, wheel.levels_of_detail, -width / 2000, rear
    # FH4 TireCompound morph basis. The paired LR model already contains
    # both tyres on one spindle, at the combined axle-specific width.
    model = lib.model(source)
    model.set_weights(((width * aspect / 100 - 225 + rim * 12.7) / 275, (rim - 10) / 14, 0, 0, 0), width / 1000)
    yield "TireCompound", model, 127, -width / 2000, rear
    for md in _rotors(scene, bone):
        # The single wheel is centred on the vehicle. Its scene
        # translation is not an outer face. Project the brake offset
        # onto the wheel axis (reversed for the right-side model).
        x = md.transform[3][0]
        if single:
            shift = x * wheel.transform[0][0]
        else:
            offset = spindle_x if spindle_x is not None else x - wheel.transform[3][0]
            shift = offset - width / 2000
        yield "Brakes", lib.model(lib.read(md.path)), md.levels_of_detail, shift, rear
    if shared and spindle_x is not None:
        # A common rim has one local spindle X, but CarScene still binds
        # each rotor independently, including a missing LR rotor.
        for md in _rotors(scene, "spindleLR"):
            yield "Brakes", lib.model(lib.read(md.path)), md.levels_of_detail, spindle_x - width / 2000, True


def tyre_sources(cars, spec, *, hidden=()):
    """Front tyre bytes and an optional rear source requiring independent axle fits."""
    name = spec.tyre_model
    with zipfile.ZipFile(cars / "_library/scene/tires" / f"tire_{name}.zip") as z:
        common = f"tireL_{name}.modelbin"
        if common.casefold() not in {path.casefold() for path in z.namelist()}:
            return z.read(member(z, f"tireLF_{name}.modelbin")), z.read(member(z, f"tireLR_{name}.modelbin"))
        front = z.read(member(z, common))
    # A shared tyre file is a morph basis. Scaling a finished front
    # wheel to the rear tyre would also scale its rim and rotor, even
    # when the rim diameter is unchanged. See research/fh4-tyres.md.
    separate = hidden or tuple(spec.rear_tyre or spec.tyre) != tuple(spec.tyre)
    return front, front if separate else None


def _distinct_rims(scene):
    paths = {
        m.path
        for m in scene.part_wheels.models
        if m.draw_groups & EXTERIOR and spindle(m.bone_name) in ("spindleLF", "spindleLR")
    }
    return len(paths) > 1


def _shared_rim(scene, tyres):
    return tyres[1] is None and not _distinct_rims(scene)


def _nominal_tyre(size):
    """Nominal (width, radius) in metres from Data_Car (width_mm, aspect_pct, rim_in).

    Matches ForzaTech showroom 0x8265C5D8..0x8265C628:
    R_nom = 0.0127 * WheelDiameterIN + 0.01 * W_nom * Aspect.
    """
    width, aspect, rim = size
    return width / 1000.0, (rim * 25.4 + 2.0 * width * aspect / 100.0) / 2000.0


def _rake_pose(layout, front_radius, rear_radius):
    """Axle-height pitch pivot (y_pivot, mid_z, theta, wb_eff) for unequal stock ride heights.

    ForzaTech (FH1 0x8265CC8C..0x8265CD70, 0x82BF6904, 0x82D33530) places hubs in body space at
    Y = B_y + R_nom - DefRideHeight and pitches the body along (0, H_f - H_r, WB).
    DSF's ground height 0088F595 (spec+0x48F0 = R_0 - hub_0.y) and static/preview draw 008A7E00
    require level tyre bottoms (Y_bot_f == Y_bot_r), matching 134/140 vanilla four-wheel hosts.
    Pivoting about the axle-height midpoint (0, B_y + (R_f + R_r)/2 - (H_f + H_r)/2, mid_z)
    by theta = atan2(H_r - H_f, WB) keeps tyre bottoms strictly level and bounds hub-to-arch
    residual to <= 0.935 mm longitudinal / <= 0.014 mm vertical across all 759 FH4 stock cars.
    """
    if layout is None or layout.front_ride_height is None or layout.rear_ride_height is None:
        return None
    h_f, h_r = layout.front_ride_height, layout.rear_ride_height
    y_pivot = layout.mid_y + 0.5 * (front_radius + rear_radius) - 0.5 * (h_f + h_r)
    theta = math.atan2(h_r - h_f, layout.wheelbase)
    wb_eff = math.hypot(layout.wheelbase, h_r - h_f)
    return y_pivot, layout.mid_z, theta, wb_eff


def _pitch_point(point, y_pivot, mid_z, c, s):
    x, y, z = point
    dy, dz = y - y_pivot, z - mid_z
    return (x, y_pivot + dy * c + dz * s, mid_z - dy * s + dz * c)


def _pitch_vector(vec, c, s):
    x, y, z = vec
    return (x, y * c + z * s, -y * s + z * c)


def _pitch_vertices(verts, y_pivot, mid_z, c, s):
    if isinstance(verts, carbin._VertexPool) and verts._arrays is not None:
        # Apply the scalar formulas column-wise, in Forza space. Compute both
        # columns from the original binary64 values, even for shared meshes.
        xyz, nrm, uv, uv1, ao = carbin.pool_arrays(verts)
        points, normals = xyz.copy(), nrm.copy()
        _, points[:, 1], points[:, 2] = _pitch_point(xyz.T, y_pivot, mid_z, c, s)
        _, normals[:, 1], normals[:, 2] = _pitch_vector(nrm.T, c, s)
        arrays = points, normals, uv, uv1, ao
        if isinstance(verts, _MeshPool):
            return _MeshPool(arrays, verts.numpy_uv)
        return carbin._VertexPool(arrays=arrays, extra_arr=verts._extra_arr)
    # Corrected needles can supply ordinary lists.
    return [
        replace(v, position=_pitch_point(v.position, y_pivot, mid_z, c, s), normal=_pitch_vector(v.normal, c, s))
        for v in verts
    ]


def _bind_dial_vertices(sec):
    # DialSection tracks identity (#1030). Rebind whenever a pool is replaced.
    for sub in sec.subsections:
        if isinstance(sub, DialSection):
            pool = sec.lod_vertices if sub.lod else sec.lod0_vertices
            sub.vertices = tuple(pool[sub.offset : sub.offset + len(sub.vertices)])


def _pitch_sections(sections, y_pivot, mid_z, c, s, seen):
    for sec in sections:
        if id(sec) in seen:
            continue
        seen.add(id(sec))
        for attr in ("lod_vertices", "lod0_vertices"):
            verts = getattr(sec, attr)
            if not verts:
                continue
            setattr(sec, attr, _pitch_vertices(verts, y_pivot, mid_z, c, s))
        _bind_dial_vertices(sec)


def _apply_rake_pitch(
    body, cabin, backing, dials, tracks, y_pivot, mid_z, theta, *, door_hinges=None, plate_locators=None
):
    """Rigidly pitch all non-wheel body-frame geometry, gauges, backing, popup tracks, door hinges and plate locators."""
    if abs(theta) <= 1e-6:
        return
    c, s = math.cos(theta), math.sin(theta)
    seen = set()
    _pitch_sections(body, y_pivot, mid_z, c, s, seen)
    _pitch_sections(cabin, y_pivot, mid_z, c, s, seen)
    rot_forza = np.array([[1.0, 0.0, 0.0], [0.0, c, s], [0.0, -s, c]], dtype=float)
    pivot_arr = np.array([0.0, y_pivot, mid_z], dtype=float)
    for item in backing:
        item.positions = (item.positions - pivot_arr) @ rot_forza.T + pivot_arr
        item.normals = item.normals @ rot_forza.T
    if plate_locators:
        for i, loc in enumerate(plate_locators):
            plate_locators[i] = replace(
                loc,
                positions=(loc.positions - pivot_arr) @ rot_forza.T + pivot_arr,
                normals=loc.normals @ rot_forza.T,
            )
    for gauge, _ in dials.values():
        gauge.pivot = _pitch_point(gauge.pivot, y_pivot, mid_z, c, s)
        gauge.normal = _pitch_vector(gauge.normal, c, s)
    if door_hinges:
        for role, hinge in list(door_hinges.items()):
            door_hinges[role] = replace(
                hinge,
                pivot=_pitch_point(hinge.pivot, y_pivot, mid_z, c, s),
                axis=_pitch_vector(hinge.axis, c, s),
            )
    # Popup track keys live in DSF vehicle space (Placement negates x and z), where
    # P_dsf = diag(-1, 1, -1) P_forza diag(-1, 1, -1) maps (x, y, z) -> (x, c*y - s*z, s*y + c*z).
    for name, (hinge, track) in list(tracks.items()):
        new_hinge = _pitch_point(hinge, y_pivot, mid_z, c, s)
        new_trans = tuple(
            panel_animation.Key(k.x, c * k.y - s * k.z, s * k.y + c * k.z, k.time) for k in track.translation
        )
        new_rot = tuple(panel_animation.Key(k.x, c * k.y - s * k.z, s * k.y + c * k.z, k.time) for k in track.rotation)
        tracks[name] = (new_hinge, replace(track, translation=new_trans, rotation=new_rot))


def dimensions(
    scene,
    wheel,
    *,
    layout=None,
    hidden=(),
    tyre_widths=None,
    tyre_radii=None,
    front_drawn_radius=None,
):
    p = {spindle(m.bone_name): m.transform[3] for m in scene.part_wheels.models}
    ends = {"spindleLF", "spindleLR", "spindleRF", "spindleRR"}
    middle = None
    if set(p) == ends | {"spindleLM", "spindleRM"}:
        # Non-front wheels use the rear track in the FH4 presentation transform.
        outer = layout.rear_outer if layout else abs(p["spindleRM"][0] - p["spindleLM"][0])
        mid = layout.middle_z if layout else None
        middle = (outer, mid if mid is not None else -p["spindleLM"][2])
    elif set(p) != ends:
        raise ValueError(f"Unsupported spindle layout: {sorted(p)}")
    front_bone, single_front = _axle_binding(hidden, "F")
    rear_bone, single_rear = _axle_binding(hidden, "R")
    front, rear = p[front_bone], p[rear_bone]
    radius, width = tyre_size(wheel)
    anchor_front = anchor_rear = None
    ride_height = radius - front[1]
    if layout:
        # Stock Model*TrackOuter spans the outside faces. ForzaTech (0x8265CD20)
        # subtracts the nominal Data_Car width once per axle.
        span, rear_span = layout.front_outer, layout.rear_outer
        wheelbase, mid_z = layout.wheelbase, layout.mid_z
        if tyre_widths is not None:
            anchor_front, anchor_rear = tyre_widths
        nom_r_f, nom_r_r = tyre_radii if tyre_radii is not None else (radius, radius)
        rake = _rake_pose(layout, nom_r_f, nom_r_r)
        if rake is not None:
            y_pivot, _, theta, wheelbase = rake
            y_hub_f = y_pivot + 0.5 * (nom_r_f - nom_r_r)
            drawn_front_r = front_drawn_radius if front_drawn_radius is not None else radius
            ride_height = drawn_front_r - y_hub_f
            if middle is not None and abs(theta) > 1e-6:
                y_m = layout.mid_y + nom_r_r - layout.rear_ride_height
                _, _, mid_z_rot = _pitch_point((0.0, y_m, middle[1]), y_pivot, mid_z, math.cos(theta), math.sin(theta))
                middle = (middle[0], mid_z_rot)
            source = "FH4 stock Data_CarBody track, wheelbase and DefRideHeight"
        else:
            source = "FH4 stock Data_CarBody track and wheelbase, scene spindle height"
    else:
        # Partial exports have no stock body. A badge on a three-wheeler
        # cannot locate an outer tyre face. Use the real tyre's own width.
        widths = tyre_widths or (width, width)
        span = widths[0] if single_front else abs(p["spindleRF"][0] - p["spindleLF"][0])
        rear_span = widths[1] if single_rear else abs(p["spindleRR"][0] - p["spindleLR"][0])
        wheelbase, mid_z = front[2] - rear[2], -(front[2] + rear[2]) / 2
        source = "FH4 spindle transforms"
        if single_front or single_rear:
            source += " + single tyre width"
    return CarDims(
        wheelbase,
        mid_z,
        span,
        radius,
        width,
        source,
        ride_height,
        rear_span,
        tyre_centre(wheel),
        middle,
        anchor_front,
        anchor_rear,
    )


def _rotor_draws(wheel, common, centre):
    from dsfforza.convert.forza2dsf.vertices import RIGID, encode_vertices_batch

    result = defaultdict(Counter)
    brakes = wheel.subsections[common:]
    if not brakes:
        return result
    # Same measured tyre on both axles, so wheel_point has unit scale.
    # Compare DSF's actual position and normal encoding, before baking
    # axle-specific sky. FH4 solid UVs are exact half floats on one sheet.
    start = min(min(sub.indices) for sub in brakes)
    p, n, uv, *_ = carbin.pool_arrays(wheel.lod_vertices)
    pos = (p[start:] - centre) * (-1, 1, -1)
    normal = n[start:] * (-1, 1, -1)
    # Use the compact encoding of the undamaged attributes shared by
    # all three strides. The rotor's actual material can use 28 or 32.
    stride = 20
    data = encode_vertices_batch(stride, pos, uv[start:], None, normal, [RIGID] * len(pos), np.zeros(len(pos)))
    corners = np.frombuffer(data, dtype=f"V{stride}").tolist()
    for sub in brakes:
        for indices in sub.triangles():
            a, b, c = (corners[i - start] for i in indices)
            result[sub.lod][sub.material, min((a, b, c), (b, c, a), (c, a, b))] += 1
    return result


def _rotor_lods(front, rear):
    """Changed draws after the shared rim and tyre. Keep winding and triangle multiplicity."""

    # The shared lists contain the same subsection objects up to the first brake.
    common = 0
    for left, right in zip(front.subsections, rear.subsections, strict=False):
        if left is not right:
            break
        common += 1

    centre = tyre_centre([front])
    a, b = (_rotor_draws(wheel, common, centre) for wheel in (front, rear))
    return {lod for lod in a.keys() | b.keys() if a[lod] != b[lod]}


def _bind_rear(inputs, spec, front, rear, *, separate_tyres, shared):
    rear.name = "wheel"
    if shared:
        inputs.rear_wheel_lods = _rotor_lods(front, rear)
        if not inputs.rear_wheel_lods:
            return
    elif not separate_tyres and rear == front:
        # Different CarScene paths can decode to identical sections (C-Type, MG TA).
        return
    inputs.rear_wheel = [rear]
    # A rim or rotor change alone keeps the shared tyre's measured fit.
    if separate_tyres:
        inputs.tyres = {}
        for axle, (width, aspect, rim) in (("front", spec.tyre), ("rear", spec.rear_tyre or spec.tyre)):
            # Same Data_Car units and shared rear-part split as wheels.axle_tyres.
            inputs.tyres[axle] = ((rim * 25.4 + 2 * width * aspect / 100) / 1000, width / 1000)
