"""Keep stock lamp assemblies that would disappear from every traffic LOD (#103)."""

from collections import defaultdict
from dataclasses import replace

from dsfforza.convert import lights
from dsfforza.convert.forza_materials import glass_name
from dsfforza.formats.carbin import SubSection


class _TrafficDraw(SubSection):
    """Extra draw for the visual full entry. Survives dataclasses.replace during planning."""


def draw_body(body, *, traffic):
    """Plan both variants together so texture and lamp bindings cover every draw.
    Keep the original coarse meshes for shadows, cockpit and exterior.
    """

    def select(s):
        levels = {u.lod for u in s.subsections if isinstance(u, _TrafficDraw)}
        if not levels:
            return s
        keep = [u for u in s.subsections if u.lod not in levels or isinstance(u, _TrafficDraw) == traffic]
        return replace(s, subsections=keep)

    result = [select(s) for s in body]
    return body if all(x is y for x, y in zip(result, body, strict=True)) else result


def _xs(section, sub):
    vertices = section.vertices_for(sub)
    return (vertices[i].position[0] for tri in sub.triangles() for i in tri)


def _pair_lod(parts, material, targets, existing):
    left, right, *covers = parts
    if material == "head_light" and any(
        u.lod in targets and u.indices and u.material in lights.REFLECTORS for s in (left, right) for u in s.subsections
    ):
        # Retained bowls have their own bare-headlight path in LampPlan.
        return None
    levels = [{u.lod for u in s.subsections if u.material == material and u.indices} for s in (left, right)]
    common = levels[0] & levels[1]
    for s in covers:
        common &= {u.lod for u in s.subsections if u.indices}
    # Positive LODs share a vertex pool. LOD 0 belongs to a different pool.
    lod = max((level for level in common if 0 < level < min(targets)), default=None)
    if lod is None or not existing:
        return lod
    # A centre stop lamp can survive on its own (308). Only leave it
    # out of the presence check if it lies wholly between the two emitters.
    a, b = sorted(
        sorted(x for u in s.subsections if u.lod == lod and u.material == material for x in _xs(s, u))
        for s in (left, right)
    )
    if a and b and all(a[-1] < x < b[0] for s, u in existing for x in _xs(s, u)):
        return lod
    return None


def traffic_lamps(car, targets, log):
    """Prepare both variants, drawing just the matching pair for each pass."""
    if not targets:
        return car
    sections = defaultdict(list)
    present = defaultdict(list)
    for section in car.body:
        sections[glass_name(section.name)].append(section)
        for sub in section.subsections:
            if sub.lod in targets and sub.indices and sub.material in lights.TECHNIQUE_FUNCTION:
                present[lights.TECHNIQUE_FUNCTION[sub.material][0]].append((section, sub))
    # Replacing an assembly must not remove an independent emitter, e.g.
    # a reverse bulb that still needs its own damage parent.
    emitting = {glass_name(s.name) for fn, rows in present.items() if fn != lights.LENS for s, _ in rows}
    replacements = {}
    for lamp, glass, material in (("taillight", "tl", "tail_light"), ("headlight", "hl", "head_light")):
        names = [lamp + side for side in "lr"] + ["glass" + side + glass for side in "lr"]
        existing = present[lights.TECHNIQUE_FUNCTION[material][0]]
        if any(len(sections[name]) != 1 or name in emitting for name in names):
            continue
        parts = [sections[name][0] for name in names]
        lod = _pair_lod(parts, material, targets, existing)
        if lod is None:
            continue
        log(f"{lamp}: keeping source LOD {lod} assemblies for traffic LODs {sorted(targets)}")
        for s in parts:
            source = [u for u in s.subsections if u.lod == lod]
            extra = [
                _TrafficDraw(u.material, at, u.index_type, u.uv_transform, u.indices)
                for at in sorted(targets)
                for u in source
            ]
            replacements[id(s)] = replace(s, subsections=[*s.subsections, *extra])
    if not replacements:
        return car
    return replace(car, body=[replacements.get(id(s), s) for s in car.body])
