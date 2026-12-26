"""FH4 opening-panel detail in the full entry's mask 4 panel and merged
draws. See research/fh4-forzavista.md.
"""

from __future__ import annotations

import copy
import math
import struct
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import PureWindowsPath

import numpy as np

from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import paint
from dsfforza.formats import carbin

SLOD = 1  # CarRenderModel11 and Mesh LOD masks, before numbered LOD0
# Rigid modelbin bones, mapped to UPVH roles (research/damage.md).
BONES = {
    "engine": ("root", 38),
    "enginebay": ("root", 38),
    "trunkbay": ("root", 38),
    "hoodliner": ("bonehood", 4),
    "trunkliner": ("bonetrunk", 5),
}


@dataclass
class DrivingSection(carbin.SubSection):
    """Keep source ownership through split_exposed's dataclasses.replace."""

    assembly: str = field(compare=False)


@dataclass
class Draw:
    assembly: str
    positions: np.ndarray
    normals: np.ndarray
    indices: np.ndarray
    rgb: tuple[int, int, int] | None  # None uses the full entry's selectable body paint.
    bundled_bay: bool = False

    @property
    def primary_paint(self):
        return self.rgb is None


def model_assembly(model):
    if not hasattr(model, "attachment"):
        return None
    name = PureWindowsPath(model.attachment[1]).stem.lower().split("_")[0]
    return name if name in BONES else None


def without_detail(car):
    return replace(car, scene=replace(car.scene, forzavista=[]))


def bind(ns):
    """Retain the F0 vectors the Blender reader skips (ShaderParameter v3)."""
    original = ns["ShaderParameter"].deserialize

    def deserialize(self, stream):
        original(self, stream)
        if self.type == 0 and self.hash in (2475239088, 2916885314):
            end = stream.tell()
            self.value = struct.unpack("<4f", stream[end - 16 : end])

    ns["ShaderParameter"].deserialize = deserialize


def reflectance(diffuse, f0):
    """Normal-incidence linear energy, encoded for the DSF sRGB sampler."""
    return tuple(round(paint.linear_to_srgb(d * (1 - f) + f) * 255) for d, f in zip(diffuse[:3], f0[:3], strict=True))


# CarLightScenario.pc.pso CBMP bytes 0, 16, 32. See the shader table in the note.
_INTERIOR = {
    "int_ch2_simplenormalao_glossvar": (1472405926, 2475239088, 3222774398),
    "int_ch2_simplenormalao_glossvar_001": (1472405926, 2475239088, None),
    "int_ch2_simple_glossvar_001": (1940513503, 2916885314, None),
    "int_simplediffuse": (1472405926, 2475239088, em.COLOUR),
}


def swatch(ns, mat):
    from dsfforza.convert import fh4

    shader = mat.params.shader_name
    fields = mat.params.parameters

    def value(key):
        return getattr(fields.get(key), "value", None)

    def product(a, b):
        return tuple(x * y for x, y in zip(value(a)[:3], value(b)[:3], strict=True))

    if shader in _INTERIOR:
        d, f, scale = _INTERIOR[shader]
        if value(d) and value(f) and (scale is None or value(scale)):
            return reflectance(value(d), product(f, scale) if scale else value(f))
    elif shader == "ext_simplemetal" and value(em.COLOUR) and value(2475239088):
        return reflectance((0, 0, 0), product(em.COLOUR, 2475239088))
    elif shader in ("ch2diffnormglossalphaemissive", "m_ch2normglossalphaemissive", "m_ch1normglossalphaemissive"):
        if value(em.COLOUR) and value(em.MULTIPLIER):
            diffuse = value(4015836681) if shader.startswith("ch2") else (0, 0, 0)
            if diffuse:
                return reflectance(diffuse, product(em.COLOUR, em.MULTIPLIER))
    # Same constant colour and unresolved-material policy as Sheets.uv.
    return fh4.swatch(ns, mat) or (255, 255, 255)


def candidates(parts):
    """Use one complete source level. Do not overlay a visible driving engine."""
    from dsfforza.convert import fh4

    models = defaultdict(list)
    for _, model, mask, _, _ in parts:
        if not getattr(model, "draw_groups", 0) & fh4.EXTERIOR:
            continue
        name = model_assembly(model)
        if name:
            models[name].append((model, mask))
    visible = any(mask & ~SLOD for _, mask in models.get("engine", ()))
    for name, rows in models.items():
        if visible and name in ("engine", "enginebay"):
            continue
        for model, mask in rows:
            if not mask & SLOD:
                continue
            for mesh in model.meshes:
                if mesh.material_id < 0 or mesh.render_pass != 0x11 or not mesh.levels_of_detail & SLOD:
                    continue
                if mesh.skinning_elements_count or mesh.bone_index < 0:
                    continue
                bone = model.skeleton.bones[mesh.bone_index].name.lower()
                if bone == BONES[name][0]:
                    yield name, model, mesh


def collect(lib, parts, draws):
    from dsfforza.convert import fh4

    if draws is None:
        return
    for name, model, mesh in candidates(parts):
        mat = model.materials[mesh.material_id]
        if mat.name.lower().split("|")[0] == "backfacinggeo":
            continue
        xyz, nrm, _, indices = fh4.decode(model, mesh)
        used, local = np.unique(indices, return_inverse=True)
        # Older SLOD engines include the bay in the same model. The material
        # suffix identifies the source assembly, e.g. frame|enginebay_a.
        bundled_bay = name == "engine" and mat.name.lower().endswith("|enginebay_a")
        # fh4_paint.apply already checked the complete slot, group 29 bit and
        # constant carpaint_standard switches. Even a named carpaint can be fixed.
        rgb = None if getattr(mat, "primary_paint", False) else swatch(lib.ns, mat)
        draws.append(Draw(name, xyz[used], nrm[used], local, rgb, bundled_bay))


def _span(draw):
    # DamagePlan._collect_panel_seams picks one corner's UV1 chart. At
    # most the other two corners get copies appended by _apply_split_seams_arr.
    return len(draw.positions) + (2 * (draw.indices.size // 3) if draw.primary_paint else 0)


def _split(draw):
    """Split even a single oversized source draw on triangle boundaries."""
    if _span(draw) <= 0x10000:
        yield draw
        return
    # Three distinct vertices plus any chart copies per triangle. The
    # builder handles the separate primitive count (split_scene_draws).
    step = 3 * (0x10000 // (5 if draw.primary_paint else 3))
    for start in range(0, draw.indices.size, step):
        ids, local = np.unique(draw.indices[start : start + step], return_inverse=True)
        yield replace(draw, positions=draw.positions[ids], normals=draw.normals[ids], indices=local)


def batches(draws):
    """Group compatible meshes without overflowing a local 16-bit index."""
    batch = []
    count = 0
    for draw in (part for source in draws for part in _split(source)):
        if count + _span(draw) > 0x10000:
            if batch:
                yield batch
            batch = []
            count = 0
        batch.append(draw)
        count += _span(draw)
    if batch:
        yield batch


def _palette(builder, damage, textures, draws):
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.formats.vehicle_mesh import child, payload

    stream, full, _, _ = damage._entries
    drsp = child(child(full, "MDXN"), "DRSP")
    installed = textures.installed
    source = next(
        e for e in drsp.children if e.tag == "TEXC" and payload(stream, child(e, "UIDC"))[:8] == installed.texture
    )
    chassis = next(
        e
        for e in drsp.children
        if e.tag == "MACO" and payload(stream, child(e, "MAHE"))[:8] == installed.materials[dm.CHASSIS]
    )
    # Independent, block-aligned cells. Stop the mip chain before colours mix.
    colours = list(dict.fromkeys(d.rgb for d in draws))
    side = 1 << (((len(colours) - 1).bit_length() + 1) // 2)
    size = side * dm.SOLID_CELL
    pixels = np.zeros((side, side, 4), dtype=np.uint8)
    cells = {}
    for i, rgb in enumerate(colours):
        y, x = divmod(i, side)
        pixels[y, x, :3] = rgb
        cells[rgb] = ((x + 0.5) / side, (y + 0.5) / side)
    rgba = pixels.repeat(dm.SOLID_CELL, 0).repeat(dm.SOLID_CELL, 1)
    template = payload(stream, child(source, "DXTC"))
    blob = dm.dds_file(rgba, size, size, int(math.log2(dm.SOLID_CELL // 4)) + 1, template=template)
    tex, material = builder.new_uid(), builder.new_uid()
    drsp.children.extend(
        (dm.texture_entry(source, blob, tex), dm.retarget_material(stream, chassis, {installed.texture: tex}, material))
    )
    builder.layout[material] = dm.STRIDES[dm.CHASSIS]
    return material, cells, len(blob)


def _emit(builder, damage, material, cells, draws, pair):
    from dsfforza.convert.damage.exposed import exposed_sky
    from dsfforza.convert.forza2dsf import vertices

    positions = np.vstack([d.positions for d in draws])
    normals = np.vstack([d.normals for d in draws]) * (-1, 1, -1)
    uv = []
    indices = []
    for draw in draws:
        indices.extend((draw.indices + len(uv)).tolist())
        uv.extend([cells[draw.rgb]] * len(draw.positions))
    # Use the same facing terms as DSF's exposed chassis, without a closed lid as an AO occluder.
    tag = {"engine": "bay", "enginebay": "bay", "trunkbay": "boot", "hoodliner": "inner", "trunkliner": "inner"}[
        draws[0].assembly
    ]
    sky = [exposed_sky(tag, n) for n in normals.tolist()]
    raw = vertices.encode_vertices_batch(
        builder.layout[material][0],
        damage.place.points_array(positions),
        uv,
        uv,
        normals,
        [vertices.RIGID] * len(uv),
        sky,
    )
    sub = builder.add_flat(material, raw, indices)
    damage._finish(builder, [sub], pair, damage.full_field, record_box=False)
    return sub


@dataclass
class Replacement:
    owners: dict
    draws: list
    coarse: set = field(default_factory=set)

    @staticmethod
    def original_draw_count(damage, builder, lod, kwargs):
        """Only chassis variants allocate driving UIDs after part 0 copies."""
        from dsfforza.convert import chassis_variants
        from dsfforza.convert.forza2dsf.builder import Builder
        from dsfforza.formats.vehicle_mesh import child, payload

        stream, full, _, _ = damage._entries
        modl = payload(stream, child(child(full, "NONR"), "MODL"))
        if not chassis_variants.variant_parts(damage.upvh, {0: modl})[0]:
            return None
        # Run the unmodified mask through the same merge and primitive splits.
        # Keep the probe's panel and seam bookkeeping out of the actual car.
        plan = copy.copy(damage)
        plan.boxes = defaultdict(list)
        plan.drawn = set(damage.drawn)
        plan._seam_written = set(damage._seam_written)
        plan.report = {"panels": {}}
        probe = Builder(builder.uid_prefix, layout=builder.layout)
        parts = {}
        plan.full_lod(probe, parts, 4, lod, **kwargs)
        return merged_count(parts, kwargs["textures"])

    def separate(self, sections, triangles):
        replaced = set(self.owners)
        if any(d.bundled_bay for d in self.draws):
            replaced.add("enginebay")
        old = {id(s) for sec in sections for s in sec.subsections if getattr(s, "assembly", None) in replaced}
        return {sid: triangles.pop(sid) for sid in old.intersection(triangles)}

    def install(self, damage, builder, panels, textures):
        from dsfforza.convert.damage.tree import compact
        from dsfforza.convert.dsf_common import PAINT

        # DSF still draws part 0 after panel removal. Replace the coarse
        # ranges before merging so both paths use the same s9-bound vertices.
        for subs in panels.values():
            subs[:] = [s for s in subs if s.uid not in self.coarse]
        compact(builder, [s for s in builder.subs if s.uid not in self.coarse])
        fixed = [d for d in self.draws if not d.primary_paint]
        material, cells, size = _palette(builder, damage, textures, fixed) if fixed else (None, {}, 0)
        if len(fixed) != len(self.draws):
            # Same plain UV0 as the outer skin. _finish supplies UV1, s9,
            # s12 and damage normals before the panel and part 0 share indices.
            cells[None] = textures.paint_uv
        report = {"texture_bytes": size, "parts": {}}
        for name, pair in self.owners.items():
            draws = [d for d in self.draws if d.assembly == name]
            for primary, uid in ((False, material), (True, PAINT)):
                for batch in batches(d for d in draws if d.primary_paint == primary):
                    panels.setdefault(pair, []).append(_emit(builder, damage, uid, cells, batch, pair))
            report["parts"][name] = {
                "pair": pair,
                "triangles": sum(d.indices.size // 3 for d in draws),
                "paint_triangles": sum(d.indices.size // 3 for d in draws if d.primary_paint),
                "vertices": sum(len(d.positions) for d in draws),
            }
        damage.report["forzavista"] = report


def merged_count(parts, textures):
    # Builder.split_scene_draws splits at 65,535 primitives, then
    # rebuild_modl lists the reflection twin for each multiply draw.
    return sum(
        math.ceil(s.index_count / (3 * 0xFFFF)) * (1 + (s.material in textures.mul_to_refl)) for s in parts[0][4]
    )


def replacement(damage, mask, textures):
    if mask != 4 or textures is None:
        return None
    draws = getattr(damage.car.scene, "forzavista", ())
    owners = {}
    for name in dict.fromkeys(d.assembly for d in draws):
        role = BONES[name][1]
        pair = damage.chassis if role == 38 else damage._first((role,))
        if pair is not None and damage.panels[pair].part:
            owners[name] = pair
    if not owners:
        return None
    return Replacement(owners, [d for d in draws if d.assembly in owners])
