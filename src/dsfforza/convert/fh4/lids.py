"""Bind bonnet and boot accessories to their moving panels."""

from __future__ import annotations

import struct
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin

from .materials import PANELS

# UPVH roles of the canonical PANELS sections (damage/host.py).
_LID_ROLES = {"hooda": 4, "trunk": 5}


@dataclass
class LidSection(carbin.SubSection):
    """Keep the stock bind and any Forzavista identity through split_exposed."""

    lid_bind: tuple = field(compare=False)
    assembly: str | None = field(compare=False)


def _skin_indices(model, mesh):
    """Positive Skel influences of just this draw. Skin v1.0, research/fh4-import.md (#1218)."""
    # Mesh v1.2 already has the count, but only v1.4+ supplies the buffer ID.
    data = model.skin_buffers.get(getattr(mesh, "skinning_data_buffer_id", None))
    if data is None or len(data) < 16:
        return None
    count, size, stride, fmt = struct.unpack_from("<IIH2xI", data)
    n = mesh.skinning_elements_count
    # DXGI 34 (R16G16_FLOAT): one binary16 (weight, bone index) pair per element.
    if fmt != 34 or stride < 4 * n or size != count * stride or len(data) != 16 + size:
        return None
    ib = model.index_buffer
    start, length = mesh.start_index_location, mesh.index_count
    if ib.stride not in (2, 4) or start < 0 or length <= 0 or start + length > ib.length:
        return None
    if (start + length) * ib.stride > len(ib.stream):
        return None
    raw = np.frombuffer(ib.stream, "<u2" if ib.stride == 2 else "<u4", length, start * ib.stride)
    vertices = np.unique(raw).astype(np.int64) + mesh.base_vertex_location
    if vertices[0] < 0 or vertices[-1] >= count:
        return None
    pairs = np.ndarray((count, n, 2), "<f2", data, 16, (stride, 4, 2))[vertices]
    weights = pairs[:, :, 0]
    positive = weights > 0
    # Rounded half weights need not sum to one. Padding carries no bone identity.
    if not np.isfinite(weights).all() or (weights < 0).any() or not positive.any(axis=1).all():
        return None
    indices = pairs[:, :, 1][positive]
    if not np.isfinite(indices).all() or (indices != np.floor(indices)).any():
        return None
    return np.unique(indices).astype(int).tolist()


def _ancestor(bones, index, animated):
    seen = set()
    while 0 <= index < len(bones) and index not in seen:
        seen.add(index)
        bone = bones[index]
        name = bone.name.casefold()
        if name in animated:
            return None
        if name in ("bonehood", "bonetrunk"):
            return index
        index = bone.parent_index
    return None


def _wing_lid(model, mesh, kind, aero):
    indices = _skin_indices(model, mesh)
    if indices is None:
        return None
    bones = model.skeleton.bones
    # fh4_aero.prepare includes descendants of the moving GR2 tracks.
    animated = {name.casefold() for name in aero.affected_bones} if aero else set()
    owners = {_ancestor(bones, i, animated) for i in indices}
    if None in owners or len(owners) != 1:
        return None
    (index,) = owners
    return index if bones[index].name.casefold() == "bone" + kind else None


def _lid_bind(kind, name, tech, model, mesh, *, part="", aero=None):
    """Direct rigid bind (#1161) or a wing wholly below one lid in Skel (#1218)."""
    kind = kind.casefold()
    if kind not in ("hood", "trunk") or name not in ("body", "hooda", "trunk"):
        return None
    if fm.classify(tech)[1] == fm.LIGHTS:
        return None
    bones = model.skeleton.bones
    index = mesh.bone_index
    if mesh.skinning_elements_count:
        if name != "body" or not part.startswith("wing"):
            return None
        index = _wing_lid(model, mesh, kind, aero)
    if index is None or not 0 <= index < len(bones):
        return None
    bone = bones[index]
    key = bone.name.casefold()
    if key not in ("bonehood", "bonetrunk"):
        return None
    return kind, key, tuple(map(tuple, bone.transform))


def lid_accessories(body, sections, lod):
    """Match across emitted exterior LODs, independent of attachment order and host."""
    owners = defaultdict(set)
    for section in body:
        if section.name in _LID_ROLES:
            for sub in section.subsections:
                if isinstance(sub, LidSection):
                    owners[sub.lid_bind[1:]].add(_LID_ROLES[section.name])
    for section in sections:
        if section.name != "body":
            continue
        for sub in section.subsections:
            if sub.lod == lod and isinstance(sub, LidSection):
                kind, bone, transform = sub.lid_bind
                role = _LID_ROLES[PANELS[kind]]
                if owners.get((bone, transform)) == {role}:
                    yield sub, role
