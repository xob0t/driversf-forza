"""Bind bonnet and boot accessories to their moving panels."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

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


def _lid_bind(kind, name, tech, model, mesh):
    """Direct rigid bind only. Bone spelling does not tell us which lid opens (#1161)."""
    kind = kind.casefold()
    if kind not in ("hood", "trunk") or name not in ("body", "hooda", "trunk"):
        return None
    if fm.classify(tech)[1] == fm.LIGHTS or mesh.skinning_elements_count:
        return None
    bones = model.skeleton.bones
    if not 0 <= mesh.bone_index < len(bones):
        return None
    bone = bones[mesh.bone_index]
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
