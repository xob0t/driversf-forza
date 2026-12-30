"""FH4 exterior side glazing. See research/fh4-glass.md."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field

import numpy as np

from dsfforza.formats import carbin

# int_simpleglass CBMP bytes 0 and 20. The PC pass multiplies RGB by
# (1 - opacity) and the angle term. Tint alpha is not the opacity.
TINT = 421910975
OPACITY = 3255745165
_FRONT_DOORS = {"glasslf": "doorlf", "glassrf": "doorrf"}
DOORS = {
    **_FRONT_DOORS,
    "glasslr": "doorlr",
    "glassrr": "doorrr",
    "glasslm": "doorlr",
    "glassrm": "doorrr",
}
_PANE_ROLES = (
    ("glassLF", 31),
    ("glassRF", 32),
    ("glassLR", 54),
    ("glassLM", 54),
    ("glassRR", 55),
    ("glassRM", 55),
)
_REAR_ROLES = frozenset({54, 55})


@dataclass(frozen=True, slots=True)
class DoorDraw:
    """One stock attachment and modelbin mesh, shared by its views and LODs."""

    attachment: int
    path: str
    mesh: int
    kind: str
    part: str
    shader: str
    bone: str
    transform: tuple


@dataclass
class DoorSection(carbin.SubSection):
    origin: DoorDraw = field(compare=False, repr=False)


def door_assignments(damage, lod):
    """Count surviving triangles by source draw and raw damage pair, including split draws."""
    body = damage.car.body
    labels = damage.assignment(body, lod)
    counts = Counter()
    for section in body:
        for sub in section.subsections:
            if isinstance(sub, DoorSection) and sub.lod == lod:
                for pair, indices in labels.sub_pairs_ks(id(sub), len(sub.tri_array())).items():
                    counts[sub.origin, pair] += len(indices)
    return counts


def _rear_door_ok(pos, rows, archive, rear_axle_state) -> bool:
    side = DOORS[pos][-2:].upper()
    if side not in ("LR", "RR"):
        return True
    from dsfforza.convert import fh4_doors

    door_rows = [(model, mesh) for kind, model, mesh, *_ in rows if kind == "Doors"]
    if not door_rows:
        return False
    model0, mesh0 = door_rows[0]
    transform = model0.skeleton.bones[mesh0.bone_index].transform
    if not rear_axle_state[0]:
        rear_axle_state[1] = fh4_doors._rear_axle_z(archive)
        rear_axle_state[0] = True
    return fh4_doors._is_rear_side_door(side, transform, door_rows, rear_axle_state[1])


def door_panes(parts, panes, archive, *, bindings=None):
    """Source evidence only. DSF still has to provide a swinging door."""
    from dsfforza.convert import fh4

    groups = defaultdict(list)
    by_door = defaultdict(list)
    for pos, door in DOORS.items():
        by_door[door].append(pos)
    for kind, model, mask, *_ in parts:
        if kind not in ("Doors", "Windows", "InteriorWindows"):
            continue
        for mesh, part, mat, lods, driver in fh4.selected_meshes(kind, model, mask, panes):
            shader = mat.params.shader_name
            if kind == "Doors":
                for pos in by_door.get(part, ()):
                    groups[pos].append((kind, model, mesh, part, shader, lods, driver))
            else:
                pos = fh4.pane_position(part, shader)
                if pos in DOORS:
                    groups[pos].append((kind, model, mesh, part, shader, lods, driver))
    rear_axle_state = [False, None]
    proved = {
        pos
        for pos, rows in groups.items()
        if _attached(pos, rows)
        and _opens(archive, DOORS[pos][-2:].upper())
        and _rear_door_ok(pos, rows, archive, rear_axle_state)
    }
    if bindings is not None:
        for pos in proved:
            _, model, mesh, *_ = groups[pos][0]
            bone = model.skeleton.bones[mesh.bone_index]
            bindings[pos] = bone.name, tuple(map(tuple, bone.transform))
    return proved


def door_origin(bindings, kind, model, mesh, part, mat):
    """Keep direct rigid companions of a proved door separate from its moving children."""
    if not bindings or kind not in ("Doors", "Windows", "InteriorWindows"):
        return None
    if mesh.skinning_elements_count or not 0 <= mesh.bone_index < len(model.skeleton.bones):
        return None
    bone = model.skeleton.bones[mesh.bone_index]
    transform = bindings.get(bone.name)
    if transform is None or tuple(map(tuple, bone.transform)) != transform:
        return None
    # The selected mesh is the original object. Its modelbin ordinal
    # distinguishes even identical siblings, including skipped passes.
    index = next(i for i, item in enumerate(model.meshes) if item is mesh)
    return DoorDraw(*model.attachment, index, kind, part, mat.params.shader_name, bone.name, transform)


def _attached(pos, rows):
    # Only the ordinary rigid pane, possibly made from several draws.
    # Exclude mixed assemblies including fixed quarter lights and inserts.
    skin, glass, transforms = set(), set(), set()
    paint = cabin = False
    for kind, model, mesh, part, shader, lods, driver in rows:
        bones = model.skeleton.bones
        if mesh.skinning_elements_count or not 0 <= mesh.bone_index < len(bones):
            return False
        bone = bones[mesh.bone_index]
        if bone.name != "boneDoor" + DOORS[pos][-2:].upper():
            return False
        transforms.add(tuple(map(tuple, bone.transform)))
        if kind == "Doors":
            skin.update(lods)
            paint |= bool(lods) and shader == "carpaint_standard"
        elif kind == "Windows" and part == pos and shader == "car_window":
            glass.update(lods)
        elif kind == "InteriorWindows" and part == pos + "int" and shader == "car_window_interior":
            cabin |= driver
        elif shader != "int_simplediffuse" or part not in (pos, pos + "int"):
            return False
    return paint and cabin and 1 in glass and glass <= skin and len(transforms) == 1


def _opens(archive, side):
    from dsfforza.convert import fh4

    try:
        duration, track, _ = fh4.motion(archive, "door" + side + "_open", "boneDoor" + side)
    except ValueError:
        return False  # Missing clip or no unique track on the named bone.
    # VW_94_IDR_18 translates both doors out of sight. A translation
    # alone is no evidence of a hinge. q and -q are the same orientation.
    start = track.orientation.sample(0)
    end = track.orientation.sample(duration)
    return duration > 0 and not (np.array_equal(start, end) or np.array_equal(start, -end))


def swinging_panes(damage, names):
    """Resolve source-proved sections after the finest body assignment."""
    result = {}
    has_rear = any(name in names and role in _REAR_ROLES for name, role in _PANE_ROLES)
    upvh_info = None
    if has_rear:
        from dsfforza.convert import fh4_doors

        upvh_info = fh4_doors._donor_upvh_rear_info(damage)
    # UPVH roles 31/32 are +x/-x front doors; 54/55 are +x/-x rear doors. A held
    # door can still have a damage record and detached MODL part (Peel P50).
    for name, role in _PANE_ROLES:
        if name not in names:
            continue
        panels = damage.panels_with((role,))
        if len(panels) != 1:
            continue
        panel = panels[0]
        if not (panel.pair in damage.swinging and panel.pair[0] and panel.part and panel.record.hinge >= 0):
            continue
        if role in _REAR_ROLES:
            from dsfforza.convert import fh4_doors

            if not fh4_doors._donor_rear_side_hinge(upvh_info, panel.record.hinge, role):
                continue
        result[name] = panel.pair
    return result


def cabin_panes(damage, names):
    # Use the same s9 bytes as interior_glass_skin. At a coarse retry
    # there can be no exterior pane to vote (BMW_M5_12, level 5).
    result = {name: bytes((*pair, 0, 1)) for name, pair in swinging_panes(damage, names).items()}
    body = getattr(getattr(damage, "car", None), "body", None)
    first = getattr(damage, "_first", None)
    if body and callable(first):
        from dsfforza.convert.fh4.lids import glass_lid_role

        if (role := glass_lid_role(body, "glassR")) is not None and (pair := first((role,))) is not None:
            bound = getattr(damage, "bound", None)
            s9_pair = bound(pair) if callable(bound) else pair
            result["glassR"] = bytes((*s9_pair, 0, 1))
    return result


def transmits(mat):
    fields = mat.params.parameters
    colour = getattr(fields.get(TINT), "value", None)
    opacity = getattr(fields.get(OPACITY), "value", None)
    return colour is not None and opacity is not None and opacity < 1 and any(c > 0 for c in colour[:3])


def front_inserts(parts, panes):
    """One supplementary surface per level, with a main pane and a real door."""
    from dsfforza.convert import fh4

    main = defaultdict(set)
    inserts = defaultdict(list)
    for kind, model, mask, *_ in parts:
        if kind != "Windows":
            continue
        for mesh, part, mat, lods, _ in fh4.selected_meshes(kind, model, mask, panes):
            if part not in _FRONT_DOORS or not lods:
                continue
            if mat.params.shader_name == "car_window":
                main[part].update(lods)
            elif mat.params.shader_name == "int_simpleglass":
                inserts[part].append((mesh, mat, lods))
    candidates = {
        part
        for part, rows in inserts.items()
        if _single_layer(rows, main[part])
        and all(fh4.role("Windows", part, mat) in (None, "dsf_trim_art") for _, mat, _ in rows)
    }
    if not candidates:
        return set()
    doors = {
        part
        for kind, model, mask, *_ in parts
        if kind == "Doors"
        for _, part, _, lods, _ in fh4.selected_meshes(kind, model, mask, panes)
        if 1 in lods
    }
    return {part for part in candidates if DOORS[part] in doors}


def _single_layer(rows, main):
    # DSF glass is two-sided. Leave multi-layer assemblies alone even if
    # one of the two windings disappears at another detail level.
    seen = set()
    for mesh, mat, lods in rows:
        if mesh.render_pass != 0x1C or not transmits(mat) or seen.intersection(lods):
            return False
        seen.update(lods)
    return seen <= main
