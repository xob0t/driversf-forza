"""Extract licence plate locators from stock plate base geometry."""

from __future__ import annotations

import numpy as np

from dsfforza.convert.forza2dsf.car import PlateLocator

from .materials import EXTERIOR, part_type
from .mesh import decode
from .scene import stock
from .selection import exterior_lods

# Stock FH4 licence-plate base slab identifiers across all 761 non-traffic scenes:
# 682 cars use shader retro_licenseplate_base (US_Plate_base / EU_Plate_base), and
# 25 Horizon Edition / special-edition cars use badge_clc_diffusemetallerpch1masknorm
# on the same US_Plate_base / EU_Plate_base slab mesh (707 cars / 709 draws total).
PLATE_BASE_MATERIALS = frozenset({"us_plate_base", "eu_plate_base"})


def _is_plate_base_material(mat) -> bool:
    shader = (getattr(mat.params, "shader_name", None) or "").lower()
    if shader == "retro_licenseplate_base":
        return True
    mat_name = mat.name.lower().split("|")[0]
    return shader == "badge_clc_diffusemetallerpch1masknorm" and mat_name in PLATE_BASE_MATERIALS


def plate_locators(lib, scene) -> list[PlateLocator]:
    """Extract exterior stock Plate base slabs in Forza space without adding them to car.body."""
    locators: list[PlateLocator] = []
    for md in stock(scene):
        if part_type(md.type) != "Plate" or not md.draw_groups & EXTERIOR:
            continue
        if md.bone_name != "<root>":
            raise ValueError(md.bone_name)
        model = lib.model(lib.read(md.path))
        bones = model.skeleton.bones
        for mesh in model.meshes:
            if (
                mesh.material_id < 0
                or not mesh.render_pass & 16
                or 1 not in exterior_lods(mesh.levels_of_detail & md.levels_of_detail)
            ):
                continue
            if not _is_plate_base_material(model.materials[mesh.material_id]):
                continue
            xyz, nrm, _, indices = decode(model, mesh)
            used = np.unique(indices)
            bone = bones[mesh.bone_index].name if 0 <= mesh.bone_index < len(bones) else ""
            locators.append(PlateLocator(xyz[used].copy(), nrm[used].copy(), bone))
    return locators
