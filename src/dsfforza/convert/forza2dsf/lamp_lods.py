"""Keep stock lamp assemblies that would disappear from every traffic LOD (#103)."""

from dataclasses import replace


def _pair_lod(parts, lamp, material, targets):
    # FM4 head_light and tail_light emit, whereas lights_glass and
    # textured_reflector are passive. See research/lights.md, missing lamps.
    left, right, *covers = parts
    if lamp == "headlight" and any(sub.lod in targets for s in (left, right) for sub in s.subsections):
        # Retained bowls have their own bare-headlight path in LampPlan.
        return None
    levels = [{u.lod for u in s.subsections if u.material == material and u.indices} for s in (left, right)]
    common = levels[0] & levels[1]
    for s in covers:
        common &= {u.lod for u in s.subsections if u.indices}
    # Positive LODs share a vertex pool. LOD 0 belongs to a different pool.
    return max((lod for lod in common if 0 < lod < min(targets)), default=None)


def traffic_lamps(car, targets, log):
    """Use the nearest complete, finer housing and cover pair as a unit.

    Preserve section order and all existing chase geometry. Only replace
    whole detail levels, never layer new emitters over a coarser reflector.
    """
    sections = {s.name.lower(): s for s in car.body}
    # The emitter can migrate to a different section (even to glassLTL
    # or body) when Forza simplifies a housing. Check the whole car.
    present = {u.material for s in car.body for u in s.subsections if u.lod in targets and u.indices}
    replacements = {}
    for lamp, glass, material in (("taillight", "tl", "tail_light"), ("headlight", "hl", "head_light")):
        names = [lamp + side for side in "lr"] + ["glass" + side + glass for side in "lr"]
        if material in present or not set(names) <= sections.keys():
            continue
        parts = [sections[name] for name in names]
        lod = _pair_lod(parts, lamp, material, targets)
        if lod is None:
            continue
        log(f"{lamp}: keeping source LOD {lod} assemblies for traffic LODs {sorted(targets)}")
        for s in parts:
            keep = [u for u in s.subsections if u.lod not in targets]
            source = [u for u in keep if u.lod == lod]
            keep.extend(replace(u, lod=at) for at in sorted(targets) for u in source)
            replacements[id(s)] = replace(s, subsections=keep)
    if not replacements:
        return car
    return replace(car, body=[replacements.get(id(s), s) for s in car.body])
