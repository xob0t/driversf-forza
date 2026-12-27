"""Read animation clips and bind pop-up lamps, panels and analogue gauges."""

from __future__ import annotations

import math
import struct
import zlib

import numpy as np

from dsfforza.convert import active_aero, fh4_aero
from dsfforza.convert.cockpit import geometry as instruments
from dsfforza.formats import fh4_gsf, panel_animation
from dsfforza.formats import forza_gr2 as gr

from .materials import COCKPIT, role
from .scene import member
from .selection import exterior_lods


class ClipData(gr._Data):
    """FH4 RX-7 writes uncompressed LE64 sections. Reuse the typed curve reader."""

    def __init__(self, blob):
        if len(blob) < 456 or blob[:16] != bytes.fromhex("e59b495e6f631f141e13eba990beedc4"):
            raise ValueError("expected LE64 GR2")
        version, length, crc, table, count, _, _, section, offset, tag = struct.unpack_from("<10I", blob, 32)
        if (
            (version, table, count, section, offset, tag) != (7, 72, 8, 0, 0, 0x80000039)
            or len(blob) != length
            or zlib.crc32(blob[104:]) != crc
        ):
            raise ValueError("unexpected FH4 GR2 header")
        codec, pos, n, size, _, _, _, reloc, num = struct.unpack_from("<9I", blob, 104)
        if codec or n != size or pos + n > length or reloc + num * 12 > length:
            raise ValueError("bad raw GR2 section")
        self.data = blob[pos : pos + n]
        self.links = {}
        for src, target, dest in struct.iter_unpack("<III", blob[reloc : reloc + 12 * num]):
            if src + 8 > size or src in self.links or target not in (0, 6):
                raise ValueError("bad relocation")
            self.links[src] = target, dest


def motion(z, name, bone, *, clips=None):
    data = ClipData(z.read(member(z, "Animations/" + name + ".gr2")))
    (animation,) = data.refs(120)
    duration, _step = data.read(animation + 8, "ff")
    tracks = [b for pos in data.refs(animation + 20) for b in data.array(pos + 20, 60) if data.name(b) == bone]
    (base,) = tracks
    track = gr.Track(*(gr._curve(data, data.ptr(base + off), dim) for off, dim in ((20, 4), (36, 3), (52, 9))))
    if clips is not None:
        clips[bone] = data, track
    return duration, track, data.basis()


def pivot(model, mesh):
    x, y, z, _ = model.skeleton.bones[mesh.bone_index].transform[3]
    return (x, y, -z)


def popups(z, pivots):
    tracks = {}
    for name in sorted(k for k in pivots if k.startswith("headlight")):
        side = name[len("headlight")]
        bone = "boneHeadlight" + name[len("headlight") :]
        seconds, track, basis = motion(z, "headlight" + side + "_open", bone)
        origin = track.matrix(0)
        inv = np.linalg.inv(origin)
        rot = []
        disp = []
        prev_rv = np.zeros(3)
        ticks = round(seconds * active_aero._TICKS)
        if ticks <= 0:
            raise ValueError("Expected a positive headlamp clip duration")
        for i in range(ticks + 1):
            t = i / active_aero._TICKS
            if i == 0:
                zero = panel_animation.Key(0.0, 0.0, 0.0, 0.0)
                disp.append(zero)
                rot.append(zero)
                continue
            pose = track.matrix(seconds * i / ticks)
            # The mesh pivot is the first pose's origin. Convert its Forza-space
            # movement into DSF vehicle space with active_aero._AXES, matching _rotvec.
            movement = active_aero._AXES @ (basis[:3, :3] @ (pose[:3, 3] - origin[:3, 3]))
            matrix = basis @ pose @ inv @ basis
            rv = active_aero._rotvec(matrix)
            if rv is None:
                raise ValueError("lamp rotation")
            rv = active_aero._align_rotvec(prev_rv, rv)
            prev_rv = rv
            disp.append(panel_animation.Key(float(movement[0]), float(movement[1]), float(movement[2]), t))
            rot.append(panel_animation.Key(float(rv[0]), float(rv[1]), float(rv[2]), t))
        tracks[name] = (
            pivots[name],
            panel_animation.Track(panel_animation.POPUP_HEADLAMP, tuple(disp), tuple(rot), active_aero._ZERO_TAIL),
        )
    return tracks


def groups(tracks, _body, place, _donor):
    return tuple(
        active_aero.PanelGroup((name,), place.point(hinge), (track,), owner_role=37, reuse_owner=False)
        for name, (hinge, track) in tracks.items()
    )


def _panel_groups_fn(tracks, aero, rake_pose):
    if not tracks and not (aero and aero.drawn_bones):
        return None
    return lambda body, place, donor: (
        (groups(tracks, body, place, donor) if tracks else ())
        + (fh4_aero.groups(aero, rake_pose, body, place, donor) if aero else ())
    )


def needle_arc(first, last, basis):
    # Rotation in the parent frame is last * conjugate(first). A reflected
    # frame transforms a rotation axis as an axial vector, det(B) B axis.
    first = first / np.linalg.norm(first)
    last = last / np.linalg.norm(last)
    xyz = first[3] * last[:3] - last[3] * first[:3] + np.cross(first[:3], last[:3])
    rotation = basis[:3, :3]
    axis = np.linalg.det(rotation) * rotation @ xyz
    length = np.linalg.norm(axis)
    if not np.isfinite(length) or not length:
        raise ValueError("Invalid dial sweep")
    sweep = math.degrees(2 * math.acos(float(np.clip(first @ last, -1, 1))))
    return tuple((axis / length).tolist()), sweep


def dial_inputs(z, speed_kmh, tach_rpm, *, clips=None):
    """Resolve scale and clip before separating a needle from the static cabin."""
    scales = fh4_gsf.read_archive(z) if speed_kmh is None or tach_rpm is None else {}
    inputs = {}
    for family, limit in (("speed", speed_kmh / 1.609344 if speed_kmh else None), ("tach", tach_rpm)):
        if limit is None and family not in scales:
            continue
        try:
            _, track, basis = motion(z, family + "ometer", "bone" + family.title(), clips=clips)
            first, last = track.orientation.controls[[0, -1]]
            axis, sweep = needle_arc(first, last, basis)
        except (ValueError, IndexError, KeyError, struct.error):
            if limit is not None:
                raise
            continue
        source = "FH4 GR2 sweep and printed dial endpoints"
        if limit is None:
            limit = fh4_gsf.dial_limit(scales[family], family, sweep)
            source = "FH4 GR2 sweep and GSF linear equation"
        if limit is not None:
            inputs[family] = (axis, sweep, limit, source)
    return inputs


def dial_bindings(parts, inputs):
    """Only separate a complete needle with one pivot and a matching animated bone."""
    pivots = {}
    if not inputs:
        return pivots
    invalid = set()
    for kind, model, mask, _shift, _rear in parts:
        if kind not in ("Dash", "Gauges") or not model.draw_groups & COCKPIT:
            continue
        for mesh in model.meshes:
            if (
                mesh.material_id < 0
                or not mesh.render_pass & 16
                or 1 not in exterior_lods(mesh.levels_of_detail & mask)
            ):
                continue
            part = mesh.name.split("_")[0].lower()
            bones = model.skeleton.bones
            if not 0 <= mesh.bone_index < len(bones):
                invalid.add(part)
                continue
            bone = bones[mesh.bone_index].name
            for family in inputs:
                expected = "bone" + family.title()
                if part != family and bone != expected:
                    continue
                if (
                    kind != "Dash"
                    or part != family
                    or bone != expected
                    or not role(kind, part, model.materials[mesh.material_id])
                ):
                    invalid.add(family)
                    continue
                pos = pivot(model, mesh)
                if pivots.setdefault(family, pos) != pos:
                    invalid.add(family)
    return {key: pos for key, pos in pivots.items() if key not in invalid}


def gauges(inputs, pivots, cabin):
    for family, (axis, sweep, limit, source) in inputs.items():
        name = family + "_min"
        if family not in pivots or name not in cabin:
            continue
        g = instruments.Gauge(family, pivots[family], axis, sweep, cabin[name])
        cal = instruments.calibrate_gauge(g, None, limit)
        cal.source = source
        yield family, (g, cal)
