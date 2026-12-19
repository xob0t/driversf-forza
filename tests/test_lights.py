"""lights.LampPlan head lamps for cars without a head-lamp technique, and lens
colours from their texels (synthetic sections).

uv run python tests/test_lights.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import numpy as np

from dsfforza.convert import dsf_materials, lights, trim_art
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin


class _Place:  # identity placement: Forza space is DSF space here
    def point(self, p):
        return tuple(p)

    def normal(self, n):
        return tuple(n)


def _quad(name: str, material: str, x: float, z: float) -> carbin.Section:
    pts = [(x - 0.1, 0.4, z), (x + 0.1, 0.4, z), (x - 0.1, 0.6, z), (x + 0.1, 0.6, z)]
    verts = [carbin.Vertex(p, (0, 0), (0, 0), (0.0, 0.0, 1.0)) for p in pts]
    sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 2, 1, 3])
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def _heads(sections) -> list:
    plan = lights.LampPlan.build(sections, _Place(), 0.0)
    return sorted((l.side, l.front) for l in plan.lamps.values() if l.function == lights.HEAD)


TAILS = [_quad("taillightL", "tail_light", 0.6, -2.0), _quad("taillightR", "tail_light", -0.6, -2.0)]


def test_head_technique():
    cars = [_quad("headlightL", "oldhead", 0.6, 2.0), _quad("headlightR", "oldhead", -0.6, 2.0)]
    assert _heads(cars + TAILS) == [("L", True), ("R", True)]


def test_clear_lens_is_head_lamp():
    # CHE_CorvetteGS_10: reflector under a clear lens, no head-lamp technique
    cars = [
        _quad("glassLHL", "detail_glass_clear", 0.6, 2.0),
        _quad("glassRHL", "detail_glass_clear", -0.6, 2.0),
        _quad("headlightL", "textured_reflector", 0.6, 1.95),
        _quad("headlightR", "textured_reflector", -0.6, 1.95),
    ]
    assert _heads(cars + TAILS) == [("L", True), ("R", True)]


def test_reflectors_then_covers():
    # DOD_RamSRT10_06-like: reflectors, amber lens only; MIT_HKS_06: cover glass only
    ram = [_quad("headlightL", "textured_reflector", 0.6, 2.0), _quad("headlightR", "textured_reflector", -0.6, 2.0)]
    assert _heads(ram + TAILS) == [("L", True), ("R", True)]
    hks = [_quad("headlightL", "glass", 0.6, 2.0), _quad("headlightR", "glass", -0.6, 2.0)]
    assert _heads(hks + TAILS) == [("L", True), ("R", True)]


def test_decal_headlights_stay_dark():
    # NASCAR (CHE_2_MonteCarloSS_11): the headlights are badge decals
    cars = [_quad("headlightL", "badge", 0.6, 2.0), _quad("headlightR", "badge", -0.6, 2.0)]
    assert _heads(cars + TAILS) == []


RED_TEXEL, AMBER_TEXEL, CLEAR_TEXEL = (140, 40, 40, 250), (200, 120, 30, 250), (200, 200, 195, 255)


def test_texel_class():
    assert lights.texel_class(RED_TEXEL) == "red"
    assert lights.texel_class((31, 2, 2, 255)) == "red"  # a near-black red lens (S2000)
    assert lights.texel_class((160, 86, 52, 250)) == "amber"  # the Carlton's indicator band
    assert lights.texel_class(AMBER_TEXEL) == "amber"
    assert lights.texel_class(CLEAR_TEXEL) == "white"
    assert lights.texel_class((40, 60, 200, 255)) == "white"  # blue: not a lamp colour
    assert lights.texel_class(None) is None


def _functions(sections, texels: dict) -> dict:
    """{(section name): function of its lamp} with texel colours per section name."""
    by_sub = {id(sub): texels.get(sec.name) for sec in sections for sub in sec.subsections}
    plan = lights.LampPlan.build(sections, _Place(), 0.0, texel=lambda _sec, sub, _tri: by_sub[id(sub)])
    out = {}
    for sec in sections:
        for sub in sec.subsections:
            key = plan.tri_lamp.get((id(sub), 0))
            out[sec.name] = key[0] if key else None
    return out


def _strip(name: str, material: str, x: float, z: float, n: int) -> carbin.Section:
    """n triangles side by side, 0.1 m wide each, at height 0.4 to 0.6."""
    pts = [(x - 0.05 * n + 0.1 * (i // 2), 0.4 + 0.2 * (i % 2), z) for i in range(2 * n + 2)]
    verts = [carbin.Vertex(p, (0, 0), (0, 0), (0.0, 0.0, 1.0)) for p in pts]
    indices = [i + j for i in range(0, 2 * n, 2) for j in (0, 1, 2)]
    sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, indices)
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def test_red_amber_lens_lights_with_the_brakes():
    # FM4 LOT_Carlton_89: the tail lamps are one detail_glass_amber lens on red texels, the
    # tail_light bulb behind it. By technique alone the lens was an indicator (no brake light).
    car = [
        _quad("glassLTL", "detail_glass_amber", 0.6, -2.05),
        _quad("glassRTL", "detail_glass_amber", -0.6, -2.05),
        _quad("tailL", "tail_light", 0.6, -2.0),
        _quad("tailR", "tail_light", -0.6, -2.0),
    ]
    red = {"glassLTL": RED_TEXEL, "glassRTL": RED_TEXEL}
    # no other rear indicator (MIT_GTO_97): a red lamp that brakes and indicates
    got = _functions(car, red)
    assert got["glassLTL"] == got["glassRTL"] == lights.BRAKE_IND, got
    # with amber indicators of their own at the rear: a tail lamp
    ind = [_quad("indL", "indicator_left", 0.8, -2.0), _quad("indR", "indicator_right", -0.8, -2.0)]
    got = _functions(car + ind, red)
    assert got["glassLTL"] == got["glassRTL"] == lights.TAIL, got
    assert _functions(car, {})["glassLTL"] == lights.INDICATOR  # no texels: the technique decides
    assert _functions(car, {"glassLTL": AMBER_TEXEL})["glassLTL"] == lights.INDICATOR
    # all white: an amber lens tinted by its technique
    assert _functions(car, {"glassLTL": CLEAR_TEXEL})["glassLTL"] == lights.INDICATOR


def test_mostly_red_lens_is_red():
    # red with a white rim triangle: the whole lens is red (no indicator speckles in it);
    # an amber cell keeps indicating
    lens = _strip("glassLTL", "detail_glass_amber", 0.6, -2.05, 5)
    sub = lens.subsections[0]
    colours = [RED_TEXEL, CLEAR_TEXEL, RED_TEXEL, RED_TEXEL, AMBER_TEXEL]
    plan = lights.LampPlan.build([lens], _Place(), 0.0, texel=lambda _sec, _sub, tri: colours[tri[0] // 2])
    got = [plan.tri_lamp[(id(sub), k)][0] for k in range(5)]
    assert got == [lights.TAIL] * 4 + [lights.INDICATOR], got
    # not mostly red: the clear part stays the technique's amber
    colours = [RED_TEXEL, CLEAR_TEXEL, CLEAR_TEXEL, RED_TEXEL, AMBER_TEXEL]
    plan = lights.LampPlan.build([lens], _Place(), 0.0, texel=lambda _sec, _sub, tri: colours[tri[0] // 2])
    got = [plan.tri_lamp[(id(sub), k)][0] for k in range(5)]
    assert got == [lights.TAIL, lights.INDICATOR, lights.INDICATOR, lights.TAIL, lights.INDICATOR], got


def test_red_texels_rear_only():
    # front amber lenses keep their technique whatever their texels (indicators)
    car = [_quad("glassLHL", "detail_glass_amber", 0.6, 2.0), _quad("glassRHL", "detail_glass_amber", -0.6, 2.0)]
    got = _functions(car + TAILS, {"glassLHL": RED_TEXEL, "glassRHL": RED_TEXEL})
    assert got["glassLHL"] == got["glassRHL"] == lights.INDICATOR, got


def test_yellow_front_lens_is_head_lamp_cover():
    # PAN_51_Esperante_05: yellow lexan (detail_glass_amber, hue about 50) over the head lamps
    # lights with them; an orange-amber front lens (the Mustang GT's bumper lamps) stays an
    # indicator even with a head_light bulb behind it
    yellow = (134, 114, 1, 162)
    assert lights.yellow_lens(yellow) and not lights.yellow_lens(AMBER_TEXEL)
    assert not lights.yellow_lens((145, 73, 26, 164)) and not lights.yellow_lens(CLEAR_TEXEL)
    car = [
        _quad("lexanLHL", "detail_glass_amber", 0.6, 2.05),
        _quad("headL", "head_light", 0.6, 2.0),
        _quad("lexanRHL", "detail_glass_amber", -0.6, 2.05),
        _quad("headR", "head_light", -0.6, 2.0),
    ] + TAILS
    got = _functions(car, {"lexanLHL": yellow, "lexanRHL": yellow})
    assert got["lexanLHL"] == got["lexanRHL"] == lights.HEAD, got
    got = _functions(car, {"lexanLHL": (145, 73, 26, 164), "lexanRHL": (145, 73, 26, 164)})
    assert got["lexanLHL"] == got["lexanRHL"] == lights.INDICATOR, got


def test_clear_lens_on_red_texels_is_tail():
    # a rear clear lens drawn on red texels lights with the brakes, not with the reverse lamp
    car = [
        _quad("glassLTL", "detail_glass_clear", 0.6, -2.05),
        _quad("revL", "reverse_light", 0.68, -2.0),  # behind part of the lens
        _quad("revR", "reverse_light", -0.68, -2.0),
    ]
    assert _functions(car, {})["glassLTL"] == lights.REVERSE
    assert _functions(car, {"glassLTL": RED_TEXEL})["glassLTL"] == lights.TAIL
    # ...but right in front of the reverse bulb it stays the reverse lamp (PEU_207RC_07)
    car[1] = _quad("revL", "reverse_light", 0.6, -2.0)
    assert _functions(car, {"glassLTL": RED_TEXEL})["glassLTL"] == lights.REVERSE


def test_red_lens_over_indicator_blinks():
    # FOR_GT_05: red lenses over drlinl/drlinr lamps. Vanilla lamps are opaque, so the bulb
    # behind never shows: the lens itself brakes and indicates.
    car = [
        _quad("glassLTL", "detail_glass_red", 0.6, -2.05),
        _quad("glassRTL", "detail_glass_red", -0.6, -2.05),
        _quad("indL", "drlinlred", 0.6, -2.0),
        _quad("indR", "drlinrred", -0.6, -2.0),
        _quad("tailL", "tail_light", 0.6, -1.8),
    ]
    got = _functions(car, {"glassLTL": RED_TEXEL, "glassRTL": RED_TEXEL})
    assert got["glassLTL"] == got["glassRTL"] == lights.BRAKE_IND, got
    plan = lights.LampPlan.build(car, _Place(), 0.0)
    flags = {l.side: l.flags >> 24 for l in plan.lamps.values() if l.function == lights.BRAKE_IND}
    assert flags == {"L": 0x19, "R": 0x1A}, flags


def test_red_lens_keeps_clear_lenses_on_their_lamp():
    # JAG_XFR_10: the tail lamp's red-texel lens joins the tail lamp; a clear lens over the
    # tail lamp's end still lights with it, not with the reverse lamp now nearer its centre
    tail = _quad("tailL", "tail_light", 0.75, -2.0)
    rev = _quad("revL", "reverse_light", 0.35, -2.0)
    red = _strip("glassRed", "detail_glass_clear", 1.2, -2.05, 6)  # x 0.9 to 1.5: pulls the tail centre out
    clear = _quad("glassL", "detail_glass_clear", 0.62, -2.05)
    got = _functions([tail, rev, red, clear], {"glassRed": RED_TEXEL})
    assert got["glassRed"] == lights.TAIL and got["glassL"] == lights.TAIL, got


def test_transparent_red_is_clear():
    assert lights.texel_class((123, 0, 0, 0)) == "white"  # VAU_Agila_11's clear lens


class _Upvh:  # what LampPlan.assign reads of a parsed UPVH: light entries with ids 0..n-1
    def __init__(self, n, places=None):
        import struct

        places = places or [(0.0, 1.0)] * n  # (x, z) of each entry as shipped (default: front centre)
        self.offsets, self.counts = {"lights": 0}, {"lights": len(places)}
        self.data = b"".join(
            struct.pack("<3f", x, 0.5, z) + b"\0" * 28 + struct.pack("<I", i) + b"\0" * 20
            for i, (x, z) in enumerate(places)
        )


def _plan(sections, entries, places=None):
    from dsfforza.formats import upvh as uv

    parse, uv.parse = uv.parse, lambda _data: _Upvh(entries, places)
    try:
        return lights.LampPlan.build(sections, _Place(), 0.0).assign(b"")
    finally:
        uv.parse = parse


def _assigned(sections, entries: int) -> dict:
    plan = _plan(sections, entries)
    return {(l.function, l.side, l.front): l.flags >> 24 for l in plan.lamps.values()}


def test_lamps_get_entries_at_their_own_end_and_side():
    # Issue #132: the Citroen DS3's and Mazda 2's head lamps broke with the tail lamps. A light
    # breaks with the panel its entry hangs under; entries were handed out in table order.
    heads = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)]
    places = [(0.6, -2.0), (-0.6, -2.0), (-0.6, 2.0), (0.6, 2.0)]  # rear L, rear R, front R, front L
    got = {(l.function, l.side): l.light_id for l in _plan(heads + TAILS, 4, places).lamps.values()}
    assert got == {(lights.HEAD, "L"): 3, (lights.HEAD, "R"): 2, (lights.TAIL, "L"): 0, (lights.TAIL, "R"): 1}, got
    # Only rear entries: the head lamps still light, on them, rather than stay dark.
    plan = _plan(heads + TAILS, 4, [(0.6, -2.0), (-0.6, -2.0), (0.6, -2.1), (-0.6, -2.1)])
    assert all(l.light_id is not None for l in plan.lamps.values())
    # A rear indicator without an entry of its own doesn't share the front one's.
    inds = [_quad("indFL", "indicator_left", 0.7, 2.0), _quad("indRL", "indicator_left", 0.7, -2.0)]
    plan = _plan(heads + TAILS + inds, 5, [(0.6, 2.0), (-0.6, 2.0), (0.6, -2.0), (-0.6, -2.0), (0.7, 2.0)])
    front = next(l for l in plan.lamps.values() if l.function == lights.INDICATOR and l.front)
    rear = next(l for l in plan.lamps.values() if l.function == lights.INDICATOR and not l.front)
    assert front.light_id == 4 and rear.light_id != 4, (front.light_id, rear.light_id)


def test_head_lamps_light_by_day():
    # Vanilla cars light a front lamp with DaytimeRunning (0x03 position lamps, or 0x1D head lamps
    # on 31 of 150); ported head lamps were 0x01 only and stayed dark by day (player report)
    heads = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)]
    got = _assigned(heads + TAILS, 8)
    assert got[(lights.HEAD, "L", True)] == got[(lights.HEAD, "R", True)] == 0x1D, got
    # with position lamps of its own, the car's head lamps stay 0x01 (vanilla 229), both sides
    # alike: 136 of the 137 vanilla vehicles with a head lamp entry on each side give both the same
    # type. Per side, a DRL on one side lit only the other head lamp by day (#573: the Bugatti
    # EB110 SS's right-only LOD 5 `drlwhite`).
    drl = [_quad("drlL", "drlwhite", 0.8, 2.0)]
    got = _assigned(heads + drl + TAILS, 8)
    assert got[(lights.HEAD, "L", True)] == got[(lights.HEAD, "R", True)] == 0x01, got
    assert got[(lights.POSITION, "L", True)] == 0x03, got
    # A DRL + indicator lamp's side is the indicator its technique follows, not where it is: the
    # BMW M3 E92 08 draws both its DRL rings with `drlinrwhite` (#573), and its left head lamp
    # alone lit by day.
    rings = [_quad("headlightL", "drlinrwhite", 0.8, 2.0), _quad("headlightR", "drlinrwhite", -0.8, 2.0)]
    plan = _plan(heads + rings + TAILS, 8)
    types = {l.type for l in plan.lamps.values() if l.function == lights.HEAD}
    assert types == {0x01}, types


def test_pop_up_lamps_keep_the_lowered_state():
    # Issue #88: both states were drawn at once. RX-7 FC: up/down pairs; NSX: "Up"; Starion:
    # glass pairs too; Stratos: headlightRup beside the lowered headlightR. A lone "...up" stays.
    from dsfforza.convert import forza2dsf

    names = [
        "body",
        "headlightLup",
        "headlightLdown",
        "headlightRUp",
        "headlightRdown",
        "glassLHLup",
        "glassLHLdown",
        "headlightL2up",
        "headlightL2",
        "cagerace",
        "lonelyup",
    ]
    sections = [carbin.Section(n, (0, 0, 0), (0, 0, 0), (0, 0, 0)) for n in names]
    kept = [s.name for s in forza2dsf.vanilla_sections(sections)]
    assert kept == ["body", "headlightLdown", "headlightRdown", "glassLHLdown", "headlightL2", "lonelyup"], kept


def test_head_lamp_unit_without_a_lamp_technique():
    # FOR_MustangGT_05 (issue #158): the round bowls are a textured_reflector in `body` under
    # the headlightL/R plain glass, and the car's only head lamp technique is elsewhere (the
    # head_light under its bumper lenses). The bowls light as the head lamp; a reflector
    # outside the cover, and one under a cover with its own head lamp, stay unlit.
    bowls = [_quad("body", "textured_reflector", 0.6, 1.9), _quad("body", "textured_reflector", -0.6, 1.9)]
    covers = [_quad("headlightL", "glass", 0.6, 2.0), _quad("headlightR", "glass", -0.6, 2.0)]
    bumper = [_quad("bumperFa", "head_light", 0.25, 2.1), _quad("bumperFa", "head_light", -0.25, 2.1)]
    other = _quad("bumperFa", "reflector", 0.0, 2.1)
    plan = lights.LampPlan.build(bowls + covers + bumper + [other] + TAILS, _Place(), 0.0)

    def lit(section):
        key = plan.tri_lamp.get((id(section.subsections[0]), 0))
        return None if key is None else (plan.lamps[key].function, plan.lamps[key].side)

    assert [lit(s) for s in bowls] == [(lights.HEAD, "L"), (lights.HEAD, "R")]
    assert lit(other) is None
    # With a head lamp technique under the cover, its reflectors are left as they were.
    own = [_quad("headlightL", "head_light", 0.6, 1.95), _quad("headlightR", "head_light", -0.6, 1.95)]
    plan = lights.LampPlan.build(bowls + covers + own + TAILS, _Place(), 0.0)
    assert [lit(s) for s in bowls] == [None, None]


def test_lexan_head_covers_are_glass_covers():
    # Race cars name their head lamp covers lexanLHL/RHL, Forza's glassLHL/RHL (#439): a car
    # with only cover glass there lights it as the head lamps, as MIT_HKS_06 does its covers.
    covers = [_quad("lexanLHL", "glass", 0.6, 2.0), _quad("lexanRHL", "glass", -0.6, 2.0)]
    assert _heads(covers + TAILS) == [("L", True), ("R", True)]


def test_rear_lamps_short_of_rear_entries_stay_at_the_rear():
    # Issue #146: a host with fewer rear entries than the car has rear lamps. The right reverse
    # lamp shares the left one's entry rather than take a front entry (it would break with the
    # front); the rear fog lamp, never lit (no Lua sets FogLights), stays unlit.
    heads = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)]
    revs = [_quad("revL", "reverse_light", 0.4, -2.0), _quad("revR", "reverse_light", -0.4, -2.0)]
    fog = [_quad("fogR", "fogred", 0.0, -2.1)]
    places = [(0.6, 2.0), (-0.6, 2.0), (0.6, 2.1), (-0.6, 2.1), (0.6, -2.0), (-0.6, -2.0), (0.4, -2.0)]
    plan = _plan(heads + TAILS + revs + fog, 7, places)
    rear = {e for e, (x, z) in enumerate(places) if z < 0}
    got = {(l.function, l.side): l.light_id for l in plan.lamps.values() if not l.front}
    assert got[(lights.REVERSE, "L")] == got[(lights.REVERSE, "R")] in rear, got
    assert got[(lights.FOG, "C")] is None, got
    assert all(i in rear for k, i in got.items() if k[0] != lights.FOG), got


def test_tailside_lamps_brake():
    # CHE_CorvetteZR1_09 (issue #103): its four round tail lamps are lindtailside/rindtailside,
    # which the cars that set them give a BrakeColor: tail, brake and indicator (0x19/0x1A).
    car = [_quad("taillightL", "lindtailside", 0.6, -2.0), _quad("taillightR", "rindtailside", -0.6, -2.0)]
    got = _assigned(car, 8)
    assert got[(lights.BRAKE_IND, "L", False)] == 0x19 and got[(lights.BRAKE_IND, "R", False)] == 0x1A, got


def test_clear_cover_lights_only_with_a_lamp_behind_it():
    # VW_GTIVR6_98 (issue #174): bumperFa's clear covers lie over reflectors with no lamp of
    # their own, 0.3 m from the head lamp. They used to light with the nearest lamp (the head
    # lamp); now only a lamp behind a cover lights it. The head lamp's own lens still does,
    # and so does a rear reflector cup of the tail lamp's section beside its bulb.
    head = [_quad("headlightL", "head_light", 0.6, 1.95), _quad("headlightR", "head_light", -0.6, 1.95)]
    lens = [_quad("glassLHL", "detail_glass_clear", 0.6, 2.0), _quad("glassRHL", "detail_glass_clear", -0.6, 2.0)]
    fog = [_quad("bumperFa", "detail_glass_clear", 0.35, 2.1), _quad("fogL", "textured_reflector", 0.35, 2.05)]
    cup = _quad("taillightL", "reflector", 0.85, -1.95)
    got = _functions(head + lens + fog + TAILS + [cup], {})
    assert got["glassLHL"] == got["glassRHL"] == lights.HEAD, got
    assert got["bumperFa"] is None, got
    assert got["taillightL"] == lights.TAIL, got


def _seen_functions(sections, seen: dict) -> dict:
    """{section name: [function of each triangle's lamp]} with the drawn texel class per section
    name (LampPlan.build `seen`)."""
    by_sub = {id(sub): seen.get(sec.name, "white") for sec in sections for sub in sec.subsections}
    plan = lights.LampPlan.build(sections, _Place(), 0.0, seen=lambda _sec, sub, _tri: by_sub[id(sub)])
    out = {}
    for sec in sections:
        for sub in sec.subsections:
            keys = [plan.tri_lamp.get((id(sub), k)) for k in range(len(list(sub.triangles())))]
            out[sec.name] = [key[0] if key else None for key in keys]
    return out


def test_red_drawn_reverse_and_indicator_brake():
    # Issue #103: Forza draws some reverse and indicator bulbs on red texels. Lit as reverse and
    # amber indicator lamps they lit white or amber when reversing or indicating and never braked.
    car = [
        _quad("revL", "reverse_light", 0.4, -2.0),
        _quad("revR", "reverse_light", -0.4, -2.0),
        _quad("indL", "indicator_left", 0.8, -2.0),
        _quad("indR", "indicator_right", -0.8, -2.0),
    ] + TAILS
    got = _seen_functions(car, {"revL": "red", "indL": "red", "indR": "red"})
    assert got["revL"] == [lights.TAIL] * 2 and got["revR"] == [lights.REVERSE] * 2, got
    # a rear indicator side drawn red brakes and indicates (vanilla's US-style 0x19/0x1A)
    assert got["indL"] == got["indR"] == [lights.BRAKE_IND] * 2, got
    # white and amber ones keep their technique
    got = _seen_functions(car, {"indL": "amber"})
    assert got["revL"] == [lights.REVERSE] * 2 and got["indL"] == [lights.INDICATOR] * 2, got
    # without the drawn texels nothing changes
    plan = lights.LampPlan.build(car, _Place(), 0.0)
    assert {l.function for l in plan.lamps.values()} == {lights.REVERSE, lights.INDICATOR, lights.TAIL}


def test_lights_gls_indicator_and_reverse_keep_shadowed_rib_triangles():
    # FH1 BMW_M3E30_91 / HON_CRXsi_91 / PEU_205T16_84: explicit outer lamp-glass techniques
    # (lights_gls_indicator_*, lights_gls_reverse_light) emit only IndicatorLightColor /
    # ReverseLightColor in Forza. Shadowed-orange rib or seam triangles classified "red" by
    # seen_sampler must stay on their indicator/reverse lamp, while 100%-red US-spec indicators
    # (VW_Beetle_04) still promote to BRAKE_IND.
    car = [
        _strip("glassLTL_ind", "lights_gls_indicator_left", 0.7, -2.0, 4),
        _strip("glassLTL_rev", "lights_gls_reverse_light", 0.35, -2.0, 4),
        _quad("glassRTL_us", "lights_gls_indicator_right", -0.7, -2.0),
    ] + TAILS

    def seen(sec, _sub, tri):
        if sec.name == "glassLTL_ind":
            return "red" if tri[0] == 0 else "amber"
        if sec.name == "glassLTL_rev":
            return "red" if tri[0] == 0 else "white"
        if sec.name == "glassRTL_us":
            return "red"
        return "red"

    plan = lights.LampPlan.build(car, _Place(), 0.0, seen=seen)
    by_sec = {
        sec.name: [
            plan.tri_lamp.get((id(sec.subsections[0]), k), (None,))[0]
            for k in range(len(sec.subsections[0].triangles()))
        ]
        for sec in car
    }
    assert set(by_sec["glassLTL_ind"]) == {lights.INDICATOR}, by_sec
    assert set(by_sec["glassLTL_rev"]) == {lights.REVERSE}, by_sec
    assert set(by_sec["glassRTL_us"]) == {lights.BRAKE_IND}, by_sec


def test_white_lens_over_a_red_drawn_reverse_bulb_stays_reverse():
    # HON_IntegraMugen_02, VW_GolfR_10: the reverse bulbs are drawn red behind a clear lens drawn
    # white. The lens lights with the reverse lamp behind it; only the bulb moves to the tail lamp.
    car = [
        _quad("glassLTL", "detail_glass_clear", 0.4, -2.05),
        _quad("revL", "reverse_light", 0.4, -2.0),
        _quad("tailL", "tail_light", 0.65, -2.0),
    ]
    got = _seen_functions(car, {"revL": "red"})
    assert got["glassLTL"] == [lights.REVERSE] * 2 and got["revL"] == [lights.TAIL] * 2, got
    got = _seen_functions(car, {"revL": "red", "glassLTL": "red"})
    assert got["glassLTL"] == [lights.TAIL] * 2, got


def test_red_reflector_round_a_reverse_bulb_lights_with_the_tail_lamp():
    # MER_S65AMG_12, KOE_Agera_11 (issue #103): a red reflector bowl round the reverse bulb lit as
    # the reverse lamp (it is inside the bowl's outline). On red texels it lights with the red
    # lamp nearest it; a white one stays the reverse lamp's, and with no red lamp near it
    # stays unlit rather than light white on reverse.
    bowl = _strip("taillightL", "textured_reflector", 0.6, -2.02, 4)  # x 0.4 to 0.8
    rev = _quad("revL", "reverse_light", 0.5, -2.0)
    tail = _quad("tailL", "tail_light", 0.75, -2.0)
    assert _seen_functions([bowl, rev, tail], {})["taillightL"][0] == lights.REVERSE
    got = _seen_functions([bowl, rev, tail], {"taillightL": "red"})["taillightL"]
    assert set(got) == {lights.TAIL}, got
    got = _seen_functions([bowl, rev, _quad("tailL", "tail_light", 1.5, -2.0)], {"taillightL": "red"})
    assert set(got["taillightL"]) == {None}, got


def test_lenses_keep_the_lamp_they_lie_over():
    # LAM_Countach_88: amber lenses over indicator bulbs drawn red stay amber indicators (the side
    # isn't mostly red once its lenses count); a red lens over a red-drawn indicator bulb is a red
    # indicator that brakes too, lens and bulb (vanilla's US-style 0x19/0x1A).
    car = [
        _quad("glassLTL", "detail_glass_clear", 0.8, -2.05),
        _quad("indL", "indicator_left", 0.8, -2.0),
        _quad("indR", "indicator_right", -0.8, -2.0),
    ] + TAILS
    got = _seen_functions(car, {"glassLTL": "amber", "indL": "red"})
    assert got["glassLTL"] == [lights.INDICATOR] * 2, got
    got = _seen_functions(car, {"glassLTL": "red", "indL": "red"})
    assert got["glassLTL"] == got["indL"] == [lights.BRAKE_IND] * 2, got
    # PON_TransAm_02: a white lens over a red reflector round the reverse bulb: the reflector
    # moves to the tail lamp, the lens stays the reverse lamp's
    bowl = _strip("taillightL", "textured_reflector", 0.6, -2.02, 4)
    lens = _strip("glassLTL", "detail_glass_clear", 0.6, -2.06, 4)
    rev = _quad("revL", "reverse_light", 0.5, -2.0)
    tail = _quad("tailL", "tail_light", 0.75, -2.0)
    got = _seen_functions([lens, bowl, rev, tail], {"taillightL": "red"})
    assert set(got["taillightL"]) == {lights.TAIL} and lights.REVERSE in got["glassLTL"], got


def test_reverse_lamps_take_an_entry_a_tail_pair_frees():
    # Issue #146: HON_S2000_03 on host 278 has five rear entries (tails, high stop lamp,
    # indicators) and its reverse lamps took a front one, breaking with the front. The tails, one
    # table type with no side, share the left one's entry and the reverse lamps take the right's.
    heads = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)]
    stop = [_quad("stop", "white_brake", 0.0, -1.9)]
    inds = [_quad("indL", "indicator_left", 0.8, -2.0), _quad("indR", "indicator_right", -0.8, -2.0)]
    revs = [_quad("revL", "reverse_light", 0.4, -2.0), _quad("revR", "reverse_light", -0.4, -2.0)]
    places = [(0.6, 2.0), (-0.6, 2.0), (0.6, 2.1)] + [(0.6, -2.0), (-0.6, -2.0), (0.0, -1.9), (0.8, -2.0), (-0.8, -2.0)]
    plan = _plan(heads + TAILS + stop + inds + revs, len(places), places)
    rear = {e for e, (x, z) in enumerate(places) if z < 0}
    got = {(l.function, l.side): l.light_id for l in plan.lamps.values() if not l.front}
    assert got[(lights.REVERSE, "L")] == got[(lights.REVERSE, "R")] in rear, got
    assert got[(lights.TAIL, "L")] == got[(lights.TAIL, "R")] in rear, got
    assert len({got[(lights.INDICATOR, "L")], got[(lights.INDICATOR, "R")], got[(lights.BRAKE, "C")]}) == 3, got
    # The freed entry carries the reverse lamp; the shared one the tail lamp's type.
    types = {lid: lamp.flags >> 24 for _, lid, lamp in plan.slots if lamp is not None}
    assert types[got[(lights.REVERSE, "L")]] == 0x08 and types[got[(lights.TAIL, "L")]] == 0x18, types
    # With a rear entry to spare the tails keep one each.
    plan = _plan(heads + TAILS + stop + inds + revs, len(places) + 1, places + [(0.0, -2.0)])
    got = {(l.function, l.side): l.light_id for l in plan.lamps.values() if not l.front}
    assert got[(lights.TAIL, "L")] != got[(lights.TAIL, "R")], got


def test_head_lamp_technique_at_the_rear_is_no_head_lamp():
    # Issue #264: a head lamp technique behind the wheelbase midpoint (the 510's coarse LOD 2 tail
    # lamps, the A4 Avant's `fullbeam` tail bulbs) was a rear head lamp that took a rear entry
    # and lit white with the head lamps. It lights with the tail lamp it lies over; one with no
    # lamp behind it or in its section (the Mini 65's plate lamp on its boot) stays unlit.
    heads = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)]
    tails = [_quad("taillightL", "tail_light", 0.6, -1.95), _quad("taillightR", "tail_light", -0.6, -1.95)]
    bulbs = [_quad("taillightL", "fullbeam", 0.6, -2.0), _quad("taillightR", "fullbeam", -0.6, -2.0)]
    plate = _quad("trunk", "oldhead", 0.0, -1.5)
    plan = lights.LampPlan.build(heads + tails + bulbs + [plate], _Place(), 0.0)
    assert sorted((l.function, l.front) for l in plan.lamps.values() if l.function == lights.HEAD) == [
        (lights.HEAD, True),
        (lights.HEAD, True),
    ]
    got = _functions(heads + tails + bulbs + [plate], {})
    assert got["trunk"] is None, got
    for sec in bulbs:
        keys = {plan.tri_lamp.get((id(sec.subsections[0]), k)) for k in range(2)}
        assert {k[0] for k in keys} == {lights.TAIL}, keys


def test_a_lamp_the_red_move_empties_takes_no_entry():
    # Issue #264: reverse lamps whose triangles are all drawn red move to the tail lamp (#103) and
    # held their entries empty (the BMW M3 E30's, Audi RS6's and Peugeot 207s'); left free, the
    # entries go to lamps that light.
    from dsfforza.formats import upvh as uv

    car = [_quad("revL", "reverse_light", 0.4, -2.0), _quad("revR", "reverse_light", -0.4, -2.0)] + TAILS
    by_sub = {id(sub): "red" for sec in car for sub in sec.subsections}
    parse, uv.parse = uv.parse, lambda _data: _Upvh(4, [(0.6, -2.0), (-0.6, -2.0), (0.4, -2.0), (-0.4, -2.0)])
    try:
        plan = lights.LampPlan.build(car, _Place(), 0.0, seen=lambda _sec, sub, _tri: by_sub[id(sub)]).assign(b"")
    finally:
        uv.parse = parse
    reverse = [l for l in plan.lamps.values() if l.function == lights.REVERSE]
    assert reverse and all(l.light_id is None for l in reverse), [(l.side, l.light_id) for l in reverse]
    assert sum(1 for _, _, lamp in plan.slots if lamp is not None) == 2


def test_a_lamp_on_a_day_lit_head_lamps_entry_glows_by_day():
    # Issue #250: the Mustang Boss 429's amber side markers (slorange, position lamps) share the
    # left head lamp's 0x1D entry when the host has none left; they glow with it by day.
    heads = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)]
    marker = _quad("body", "slorange", 0.8, 1.9)
    for v in marker.lod_vertices:  # 4 x 4 cm: under a quarter of the head lamp
        v.position = (0.8 + (v.position[0] - 0.8) * 0.2, 0.5 + (v.position[1] - 0.5) * 0.2, 1.9)
    plan = _plan(heads + [marker] + TAILS, 4, [(0.6, 2.0), (-0.6, 2.0), (0.6, -2.0), (-0.6, -2.0)])
    sub = marker.subsections[0]
    lamp = plan.lamps[plan.tri_lamp[(id(sub), 0)]]
    head = next(l for l in plan.lamps.values() if l.function == lights.HEAD and l.side == "L")
    assert lamp.function == lights.POSITION and lamp.light_id == head.light_id, (lamp.function, lamp.light_id)
    assert head.type == lights.HEAD_DAYTIME


def test_centre_piece_of_a_side_subsection_is_a_centre_lamp():
    # The Viper GTS-R's rear emblem is drawn with the `body` section's tail_light, the subsection
    # of the side tails too (#405): as a piece on the centre line (#430) it is a centre
    # lamp, the high stop lamp above the side tails, not a left and a right tail cluster.
    pts, indices = [], []
    for x0, y0, size in ((0.5, 0.4, 0.2), (-0.7, 0.4, 0.2), (-0.03, 0.62, 0.06)):
        n = len(pts)
        pts += [(x0, y0, -2.0), (x0 + size, y0, -2.0), (x0, y0 + size, -2.0), (x0 + size, y0 + size, -2.0)]
        indices += [n, n + 1, n + 2, n + 2, n + 1, n + 3]
    verts = [carbin.Vertex(p, (0, 0), (0, 0), (0.0, 0.0, -1.0)) for p in pts]
    sub = carbin.SubSection("tail_light", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, indices)
    body = carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])
    plan = lights.LampPlan.build([body], _Place(), 0.0)
    got = [plan.tri_lamp.get((id(sub), k)) for k in range(6)]
    assert got[0][:2] == (lights.TAIL, "L") and got[2][:2] == (lights.TAIL, "R"), got
    assert got[4][:2] == got[5][:2] == (lights.BRAKE, "C"), got


def _box(name: str, material: str, x0: float, x1: float, y0: float, y1: float, z: float) -> carbin.Section:
    pts = [(x0, y0, z), (x1, y0, z), (x0, y1, z), (x1, y1, z)]
    verts = [carbin.Vertex(p, (0, 0), (0, 0), (0.0, 0.0, -1.0)) for p in pts]
    sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 2, 1, 3])
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def _lamp_of(plan, section):
    return plan.tri_lamp.get((id(section.subsections[0]), 0))


def test_lamps_near_the_centre_line_but_off_it_are_a_pair():
    # #430: a piece is a centre lamp when it straddles x = 0, as vanilla's centre lamps do. The
    # Acura ARX-01b's two tail lamps sit at |x| 0.06 to 0.12 m; with the old 0.3 m threshold
    # they were one centre lamp.
    left = _box("body", "tail_light", 0.064, 0.116, 0.21, 0.33, -2.0)
    right = _box("body2", "tail_light", -0.116, -0.064, 0.21, 0.33, -2.0)
    plan = lights.LampPlan.build([left, right], _Place(), 0.0)
    assert _lamp_of(plan, left)[:2] == (lights.TAIL, "L"), _lamp_of(plan, left)
    assert _lamp_of(plan, right)[:2] == (lights.TAIL, "R"), _lamp_of(plan, right)


def test_a_bar_joining_the_side_tails_is_a_left_and_a_right_tail():
    # #430: a piece across the centre line that reaches out to the side lamps of its colour (the
    # Charger 12's tail ring) is those lamps joined, drawn by vanilla as a left and a right lamp:
    # its triangles take their side.
    bar = _box("body", "tail_light", -0.65, 0.65, 0.42, 0.62, -2.0)
    plan = lights.LampPlan.build([bar] + TAILS, _Place(), 0.0)
    sides = {plan.tri_lamp[(id(bar.subsections[0]), k)][:2] for k in range(2)}
    assert sides == {(lights.TAIL, "L"), (lights.TAIL, "R")}, sides


def test_a_clear_lens_bar_joining_the_head_lamps_is_split_without_a_head_technique():
    # A car with no head lamp technique takes its front clear lenses as head lamps (#430, #539).
    # A lens bar across the car that reaches the side lenses is those lamps joined, as
    # for the planned lamps, so its triangles take their side.
    lenses = [_quad("glassLHL", "detail_glass_clear", 0.6, 2.0), _quad("glassRHL", "detail_glass_clear", -0.6, 2.0)]
    bar = _box("bumperFa", "detail_glass_clear", -0.65, 0.65, 0.42, 0.62, 2.0)
    plan = lights.LampPlan.build(lenses + [bar] + TAILS, _Place(), 0.0)
    sides = {plan.tri_lamp[(id(bar.subsections[0]), k)][:2] for k in range(2)}
    assert sides == {(lights.HEAD, "L"), (lights.HEAD, "R")}, sides


def test_fh1_reflector_keeps_the_lamp_of_its_unit_after_the_stop_split():
    # #558: a rear reflector lights with the nearest lamp inside its outline, by lamp unit. The
    # MC12 Corsa's reflector surrounds an indicator bulb; the tail lamp beside it is a large
    # `tail_light` (now a stop lamp) and a small `taillight2S` near the reflector. Before #559 the
    # tail lamp's centre lay far off and the reflector lit with the indicator; with the stop split,
    # the small running part's own centre came nearer and the reflector glowed while rolling. By
    # unit it keeps the indicator.
    reflector = _box("taillightR", "textured_reflector", -0.80, -0.50, 0.50, 0.70, -2.05)
    bulb = _box("taillightR2", "indicator_right", -0.70, -0.66, 0.55, 0.59, -2.02)
    running = _box("taillightR3", "taillight2S", -0.56, -0.52, 0.66, 0.68, -2.02)
    stop = _box("taillightR4", "tail_light", -0.95, -0.55, 0.30, 0.68, -2.02)
    left = _box("taillightL", "tail_light", 0.55, 0.95, 0.30, 0.68, -2.02)
    plan = lights.LampPlan.build([reflector, bulb, running, stop, left], _Place(), 0.0, fh1=True)
    got = {plan.tri_lamp[(id(reflector.subsections[0]), k)][0] for k in range(2)}
    assert got == {lights.INDICATOR}, got


def test_fh1_brake_only_tail_lamps_are_stop_lamps():
    # #422 item 3, #430: on FH1 cars, Forza's lamp states decide. `tail_light` glows only when
    # braking (BrakeColor x brake), so its pieces are stop lamps (0x02) at the centre and the sides
    # alike; `taillightst` and `taillight2S` glow while running and stay tail lamps (0x18). A red
    # lens takes the state of the lamp behind it (the Charger SRT8 12: a ring of `taillightst`
    # under a red lens, the high stop `tail_light`; the RUF Yellowbird: a red lens bar over
    # `taillight2S`).
    stop = _box("trunk", "tail_light", -0.12, 0.12, 0.88, 0.91, -2.2)
    side = _box("taillightL", "tail_light", 0.57, 0.76, 0.69, 0.78, -2.2)
    running = _box("taillightR", "taillight2S", -0.78, -0.57, 0.67, 0.80, -2.2)
    over_stop = _box("glassLTL", "detail_glass_red", 0.56, 0.79, 0.66, 0.81, -2.21)
    over_running = _box("glassRTL", "detail_glass_red", -0.79, -0.56, 0.66, 0.81, -2.21)
    car = [stop, side, running, over_stop, over_running]
    plan = lights.LampPlan.build(car, _Place(), 0.0, fh1=True)
    got = {s.name: _lamp_of(plan, s)[:2] for s in car}
    assert got == {
        "trunk": (lights.BRAKE, "C"),
        "taillightL": (lights.BRAKE, "L"),
        "taillightR": (lights.TAIL, "R"),
        "glassLTL": (lights.BRAKE, "L"),
        "glassRTL": (lights.TAIL, "R"),
    }, got
    types = {plan.lamps[_lamp_of(plan, s)].type for s in (stop, side)}
    assert types == {0x02}, types
    # FM4 cars (and FH1 cars planned as before) keep the height rule: the side tail_light pieces stay
    # tail lamps, the centre one 0.1 m above them is the high stop lamp (#512).
    plan = lights.LampPlan.build(car, _Place(), 0.0)
    got = {s.name: _lamp_of(plan, s)[0] for s in car}
    assert got["taillightL"] == got["glassLTL"] == lights.TAIL and got["trunk"] == lights.BRAKE, got


def test_fh1_wide_lens_over_a_small_stop_strip_is_a_stop_lamp():
    # The CTS-V coupe 11's stop bar: a wide red lens over a narrow `tail_light` strip. A Forza lens
    # has no glow of its own, so the whole lens piece takes the state of the lamp behind it, the
    # triangles over no lamp included.
    strip = _box("trunk", "tail_light", -0.15, 0.05, 0.94, 0.96, -2.2)  # under one lens triangle
    lens = _box("trunk2", "detail_glass_red", -0.30, 0.30, 0.93, 0.99, -2.21)
    plan = lights.LampPlan.build([strip, lens] + TAILS, _Place(), 0.0, fh1=True)
    got = {plan.tri_lamp[(id(lens.subsections[0]), k)][0] for k in range(2)}
    assert got == {lights.BRAKE}, got


def test_fh1_red_lens_over_a_white_brake_bulb_is_a_stop_lamp():
    # `white_brake` is already a stop lamp (BRAKE). A red lens over it inherits its
    # brake-only state, like a lens over `tail_light` (#559).
    bulb = _box("trunk", "white_brake", -0.10, 0.10, 0.90, 0.96, -2.2)
    lens = _box("trunk2", "detail_glass_red", -0.10, 0.10, 0.90, 0.96, -2.21)
    plan = lights.LampPlan.build([bulb, lens] + TAILS, _Place(), 0.0, fh1=True)
    assert {plan.tri_lamp[(id(lens.subsections[0]), k)][0] for k in range(2)} == {lights.BRAKE}


def test_centre_entries_are_those_on_the_centre_line():
    # #430: a host entry is a centre one when no other entry is nearer its mirror image than it
    # is. Vanilla 172's reverse lamps at x +-0.123 are a left and a right entry (the old 0.15 m
    # threshold made them centre ones); its high stop lamp's entry at x 0.0001 is a centre one,
    # and so is a lone entry off the centre line (vanilla 123's at -0.111).
    import struct

    places = [(0.123, -0.1, -2.35), (-0.123, -0.1, -2.35), (0.0001, 0.6, -2.0), (0.6, 0.2, -2.3), (-0.111, 0.7, 2.4)]
    data = b"".join(struct.pack("<3f", *p) + b"\0" * 52 for p in places)
    got = lights.entry_places(data, [0x40 * i for i in range(len(places))])
    assert [got[0x40 * i] for i in range(len(places))] == [
        (False, "L"),
        (False, "R"),
        (False, "C"),
        (False, "L"),
        (True, "C"),
    ], got


def test_head_lamp_glows_in_the_colour_its_lens_passes():
    # #416: a Forza lens multiplies the light behind it by its filter, so a white head lamp behind
    # the Viper GTS-R #126's selective-yellow lexan (filter 0.85, 0.78, 0.03) glows yellow: the
    # colour table's entry 11 (1, 0.92, 0), where DSF drew it white (8). The Panoz Esperante #51's
    # amber lexan (0.36, 0.24, 0): entry 10 (1, 0.64, 0). Behind a clear lens or none: unchanged.
    assert lights.glow_colour(lights.WHITE, (0.847, 0.777, 0.033)) == 11
    assert lights.glow_colour(lights.WHITE, (0.355, 0.24, 0.0)) == 10
    assert lights.glow_colour(lights.WHITE, (0.73, 0.74, 0.73)) == lights.WHITE
    assert lights.glow_colour(lights.WHITE, (1.0, 1.0, 1.0)) == lights.WHITE
    assert lights.glow_colour(lights.XENON, (1.0, 1.0, 1.0)) == lights.XENON
    cars = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)] + TAILS
    plan = lights.LampPlan.build(cars, _Place(), 0.0)
    for lamp in plan.lamps.values():
        lamp.light_id = 1  # as if assigned
    n = {k[1]: list(plan.lamps).index(k) for k in plan.lamps if k[0] == lights.HEAD}
    sub = cars[0].subsections[0]
    assert plan.front_head_lamp(sub, 0) == n["L"]
    changed = plan.tint_heads({n["L"]: (0.847, 0.777, 0.033), n["R"]: (1.0, 1.0, 1.0)})
    assert list(changed.values()) == [(lights.WHITE, 11)], changed
    assert plan.lamps[list(plan.lamps)[n["L"]]].flags >> 16 & 0xFF == 11


# --- texel_sampler batched lookup equivalence --------------------------------------------

_SAMPLER_SIZE = 64


class _SamplerAtlases:
    def __init__(self, rng):
        self.lights = (
            _SAMPLER_SIZE,
            _SAMPLER_SIZE,
            bytearray(rng.integers(0, 256, (_SAMPLER_SIZE, _SAMPLER_SIZE, 4), dtype=np.uint8).tobytes()),
        )

    def get(self, family):
        assert family == fm.LIGHTS
        return self.lights


def _sampler_reference(atlases, reduce=None):
    """The original texel_sampler: every triangle's texels looked up on its own."""
    images, materials = {}, {}

    def sample(section, sub, tri):
        key = id(sub)
        if key not in materials:
            materials[key] = dsf_materials.resolve_lamp(section, sub, fm.classify, atlases)
        m = materials[key]
        if m.family != fm.LIGHTS or m.kind not in ("textured", "swatch"):
            return None
        if fm.LIGHTS not in images:
            w, h, rgba = atlases.get(fm.LIGHTS)
            images[fm.LIGHTS] = np.frombuffer(bytes(rgba), dtype=np.uint8).reshape(h, w, 4)
        image = images[fm.LIGHTS]
        h, w = image.shape[:2]
        pool = section.vertices_for(sub)
        uvs = dsf_materials.triangle_uv(m, [pool[i].uv0 for i in tri])
        texels = trim_art.triangle_texels(image, [(u * w, v * h) for u, v in uvs])
        if not len(texels):
            return None
        if reduce is not None:
            return reduce(texels)
        return tuple(float(c) for c in texels.mean(0))

    return sample


def _sampler_section(rng, name, material, n):
    verts = [
        carbin.Vertex(tuple(rng.normal(0, 0.3, 3)), tuple(rng.uniform(-0.2, 1.2, 2)), (0.0, 0.0), (0.0, 0.0, -1.0))
        for _ in range(n)
    ]
    idx = [int(i) for i in rng.integers(0, n, 3 * int(rng.integers(1, 80)))]
    if len(idx) >= 6:
        idx[3:6] = idx[0:3]
    scale = float(rng.choice([1.0, 0.25]))
    sub = carbin.SubSection(material, 1, 4, (0.0, scale, 0.0, scale) * 2, idx)
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def test_sampler_matches_one_triangle_at_a_time():
    rng = np.random.default_rng(17)
    asked = 0
    for case in range(20):
        atlases = _SamplerAtlases(rng)
        sections = [
            _sampler_section(
                rng, f"light{k}", str(rng.choice(["head_light", "lights_glass", "tail_light", "misc"])), 12
            )
            for k in range(6)
        ]
        for got, want in (
            (lights.texel_sampler(atlases), _sampler_reference(atlases)),
            (lights.seen_sampler(atlases), _sampler_reference(atlases, lights._seen)),
            (
                lights.texel_sampler(atlases, lambda t: int(t[:, 3].max())),
                _sampler_reference(atlases, lambda t: int(t[:, 3].max())),
            ),
        ):
            for section in sections:
                sub = section.subsections[0]
                tris = sub.triangles()
                for k in rng.permutation(len(tris)):
                    assert got(section, sub, tris[k]) == want(section, sub, tris[k]), case
                    asked += 1
                other = [int(i) for i in rng.integers(0, 12, 3)]
                assert got(section, sub, other) == want(section, sub, other)
    assert asked > 1000


def test_bind_native_optics_does_not_slice_straddling_covers():
    """v4: bind_native_optics binds s9.byte2 strictly for shatter and never slices cover geometry."""

    def forza_quad(name: str, mat: str, x0: float, x1: float, y0: float, y1: float, z: float) -> carbin.Section:
        pts = [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)]
        verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)) for p in pts]
        sub = carbin.SubSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3])
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])

    rev = forza_quad("taillightL", "reverse_light", -0.45, -0.3435, 0.50, 0.65, 2.00)
    tail = forza_quad("taillightL2", "tail_light", -0.3473, -0.20, 0.50, 0.65, 2.00)
    cover = forza_quad("glassLTL", "lights_glass", -0.46, -0.19, 0.49, 0.66, 2.02)
    sections = [rev, tail, cover]
    cover_sub = cover.subsections[0]
    optics = {id(cover_sub)}

    plan = lights.LampPlan.build(sections, _Place(), 0.0, native_lenses=optics)
    for lid, lamp in enumerate(plan.lamps.values()):
        lamp.light_id = lid

    orig_verts = len(cover.lod_vertices)
    orig_idx = list(cover_sub.indices)
    plan.bind_native_optics(sections, _Place(), 0.0, optics)
    assert len(cover.lod_vertices) == orig_verts
    assert cover_sub.indices == orig_idx
    assert plan.light_byte(cover_sub, 0) > 0


def test_bare_head_units_skips_coloured_turn_signals_and_keeps_clear_bowls():
    # BMW M635CSi 84 / BMW E36 M3 97 / AMC Pacer 77: amber corner reflectors (even with alpha=0)
    # and reflectors behind amber textured covers (lights_glass / lights_gls_noemit) must NOT be
    # promoted to white headlights by _bare_head_units, while white bowls behind untextured plain
    # glass (Mustang GT 05 — even when plain glass UVs land on red Lights texels) stay headlights.
    def _sec(name: str, subs: list[tuple[str, float, float]]) -> carbin.Section:
        verts: list[carbin.Vertex] = []
        sub_objs: list[carbin.SubSection] = []
        for mat, x, z in subs:
            base = len(verts)
            for p in ((x - 0.08, 0.4, z), (x + 0.08, 0.4, z), (x - 0.08, 0.55, z), (x + 0.08, 0.55, z)):
                verts.append(carbin.Vertex(p, (0, 0), (0, 0), (0.0, 0.0, 1.0)))
            sub_objs.append(
                carbin.SubSection(
                    mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [base, base + 1, base + 2, base + 2, base + 1, base + 3]
                )
            )
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=sub_objs)

    # Case 1: M635CSi-like — main head_light at x=±0.4, amber corner reflector (a=0) + orange lights_glass at x=±0.72
    m635 = [
        _sec("headlightL", [("head_light", 0.40, 2.00), ("reflector", 0.72, 1.98), ("lights_glass", 0.72, 2.02)]),
        _sec("headlightR", [("head_light", -0.40, 2.00), ("reflector", -0.72, 1.98), ("lights_glass", -0.72, 2.02)]),
    ] + TAILS
    tex_m635 = {}
    for s in m635[:2]:
        tex_m635[id(s.subsections[0])] = (140, 140, 140, 0)
        tex_m635[id(s.subsections[1])] = (202, 107, 31, 0)  # amber reflector with alpha=0
        tex_m635[id(s.subsections[2])] = (156, 63, 5, 216)  # orange lights_glass cover
    plan = lights.LampPlan.build(m635, _Place(), 0.0, texel=lambda _s, u, _t: tex_m635.get(id(u)))
    head_subs = {id(s.subsections[0]) for s in m635[:2]}
    assigned_subs = {sid for (sid, _k), key in plan.tri_lamp.items() if key[0] == lights.HEAD}
    assert assigned_subs == head_subs, assigned_subs

    # Case 2: E36-like — clear lights_glass cover over an amber body/reflector with a silver rim triangle
    e36 = [
        _sec("glassLHL", [("lights_glass", 0.72, 2.02)]),
        _sec("glassRHL", [("lights_glass", -0.72, 2.02)]),
        _sec(
            "body",
            [
                ("head_light", 0.45, 2.00),
                ("head_light", -0.45, 2.00),
                ("reflector", 0.72, 1.98),
                ("reflector", -0.72, 1.98),
            ],
        ),
    ] + TAILS
    e36_refl_l, e36_refl_r = e36[2].subsections[2], e36[2].subsections[3]

    def _tex_e36(_s, u, tri):
        if u in (e36[0].subsections[0], e36[1].subsections[0]):
            return (123, 123, 123, 60)
        if u in (e36_refl_l, e36_refl_r):
            # One triangle is bright amber, the second is a pale chrome rim highlight: mean stays amber.
            return (240, 90, 20, 255) if tri[0] == u.indices[0] else (190, 185, 180, 255)
        return None

    plan_e36 = lights.LampPlan.build(e36, _Place(), 0.0, texel=_tex_e36)
    e36_head_subs = {sid for (sid, _k), key in plan_e36.tri_lamp.items() if key[0] == lights.HEAD}
    assert e36_head_subs == {id(e36[2].subsections[0]), id(e36[2].subsections[1])}, e36_head_subs

    # Case 3: Mustang GT 05-like — white textured_reflector behind untextured plain glass whose UVs hit red texels
    stang = [
        _sec("headlightL", [("glass", 0.65, 2.05)]),
        _sec("headlightR", [("glass", -0.65, 2.05)]),
        _sec("body", [("textured_reflector", 0.65, 2.00), ("textured_reflector", -0.65, 2.00)]),
        _sec("bumperFa", [("head_light", 0.65, 1.60), ("head_light", -0.65, 1.60)]),
    ] + TAILS
    tex_stang = {
        id(stang[0].subsections[0]): (165, 22, 20, 190),  # plain glass UVs on red texels must NOT skip
        id(stang[1].subsections[0]): (165, 22, 20, 190),
        id(stang[2].subsections[0]): (138, 135, 151, 255),  # white reflector bowl
        id(stang[2].subsections[1]): (138, 135, 151, 255),
    }
    plan_stang = lights.LampPlan.build(stang, _Place(), 0.0, texel=lambda _s, u, _t: tex_stang.get(id(u)))
    stang_head_subs = {sid for (sid, _k), key in plan_stang.tri_lamp.items() if key[0] == lights.HEAD}
    assert id(stang[2].subsections[0]) in stang_head_subs and id(stang[2].subsections[1]) in stang_head_subs


def test_native_optics_passive_layers_never_steal_slots_or_fallback():
    """Stage 3: under native_optics=True, passive detail_glass_*, lights_glass, glass,
    textured_reflector, and reflector never create emitting lamps or fallback_lenses (#563, #275)."""
    from dsfforza.formats import upvh as uv

    # NIS_GTR_12 (#563): red lens over rear fogred must stay passive, fogred stays FOG (0x0C).
    # DOD_StealthTurbo_96 / FOR_MustangGT_05 (#275): amber lens over front head_light must stay passive.
    # LOT_Elise_99: passive textured_reflector must not steal slots from reverse_light.
    fog_lens = _quad("bumperRa", "detail_glass_red", 0.0, -2.05)
    fog_bulb = _quad("bumperRa2", "fogred", 0.0, -2.00)
    amber_l = _quad("glassLHL", "detail_glass_amber", 0.6, 2.05)
    amber_r = _quad("glassRHL", "detail_glass_amber", -0.6, 2.05)
    head_l = _quad("headlightL", "head_light", 0.6, 2.00)
    head_r = _quad("headlightR", "head_light", -0.6, 2.00)
    tail_l = _quad("taillightL", "taillight2S", 0.6, -2.00)
    tail_r = _quad("taillightR", "taillight2S", -0.6, -2.00)
    rev_l = _quad("revL", "reverse_light", 0.4, -2.00)
    refl_l = _quad("reflL", "textured_reflector", 0.6, -1.98)
    car = [fog_lens, fog_bulb, amber_l, amber_r, head_l, head_r, tail_l, tail_r, rev_l, refl_l]
    native = frozenset({id(fog_lens.subsections[0]), id(amber_l.subsections[0]), id(amber_r.subsections[0])})

    places = [(0.6, 2.0), (-0.6, 2.0), (0.6, -2.0), (-0.6, -2.0), (0.4, -2.0), (0.0, -2.0)]
    parse, uv.parse = uv.parse, lambda _data: _Upvh(len(places), places)
    try:
        plan = lights.LampPlan.build(
            car,
            _Place(),
            0.0,
            native,
            fh1=True,
            native_lenses=native,
            native_optics=True,
        ).assign(b"")
    finally:
        uv.parse = parse

    assert plan.fallback_lenses == set()
    # No fake INDICATOR from front detail_glass_amber, no fake TAIL from rear fog detail_glass_red.
    fns = {l.function for l in plan.lamps.values()}
    assert lights.INDICATOR not in fns, fns
    assert (id(fog_lens.subsections[0]), 0) not in plan.tri_lamp
    assert (id(amber_l.subsections[0]), 0) not in plan.tri_lamp
    assert (id(refl_l.subsections[0]), 0) not in plan.tri_lamp
    fog_lamp = plan.lamps[plan.tri_lamp[(id(fog_bulb.subsections[0]), 0)]]
    assert fog_lamp.function == lights.FOG and fog_lamp.type == 0x0C
    # bind_native_optics binds passive layers for shatter (s9.byte2) without polluting emit_light_map.
    passive = native | {id(refl_l.subsections[0])}
    plan.bind_native_optics(car, _Place(), 0.0, passive)
    assert plan.light_byte(refl_l.subsections[0], 0) > 0
    assert plan.emit_light_map(refl_l.subsections[0]) is None
    assert plan.emit_light_map(tail_l.subsections[0]) is not None


def test_fh1_emitting_techniques_ground_truth():
    """Stage 3: FH1 linred/rinred -> red INDICATOR (0x04/0x05), slin*orange -> DRL_IND (0x14/0x15),
    fullbeam skipped, and FH1 head_light skipped when an FH1 head emitter exists."""
    car = [
        _quad("headL", "oldhead", 0.6, 2.0),
        _quad("headR", "oldhead", -0.6, 2.0),
        _quad("fbL", "fullbeam", 0.4, 2.0),
        _quad("hlL", "head_light", 0.5, 2.0),
        _quad("slinL", "slinlorange", 0.7, 2.0),
        _quad("slinR", "slinrorange", -0.7, 2.0),
        _quad("tailL", "taillight2S", 0.6, -2.0),
        _quad("tailR", "taillight2S", -0.6, -2.0),
        _quad("indL", "linred", 0.7, -2.0),
        _quad("indR", "rinred", -0.7, -2.0),
    ]
    plan = lights.LampPlan.build(car, _Place(), 0.0, fh1=True, native_optics=True)
    # fullbeam and FH1 head_light alongside oldhead create no lamps.
    assert (id(car[2].subsections[0]), 0) not in plan.tri_lamp
    assert (id(car[3].subsections[0]), 0) not in plan.tri_lamp
    # linred/rinred are red indicators (0x04/0x05, colour RED), NOT tail lamps.
    lin = plan.lamps[plan.tri_lamp[(id(car[8].subsections[0]), 0)]]
    rin = plan.lamps[plan.tri_lamp[(id(car[9].subsections[0]), 0)]]
    assert (lin.function, lin.type, lin.colour) == (lights.INDICATOR, 0x04, lights.RED)
    assert (rin.function, rin.type, rin.colour) == (lights.INDICATOR, 0x05, lights.RED)
    # slinlorange/slinrorange are DRL_IND (0x14/0x15, colour AMBER).
    slin_l = plan.lamps[plan.tri_lamp[(id(car[4].subsections[0]), 0)]]
    slin_r = plan.lamps[plan.tri_lamp[(id(car[5].subsections[0]), 0)]]
    assert (slin_l.function, slin_l.type, slin_l.colour) == (lights.DRL_IND, 0x14, lights.AMBER)
    assert (slin_r.function, slin_r.type, slin_r.colour) == (lights.DRL_IND, 0x15, lights.AMBER)
    # An FH1 car with head_light and NO FH1 head emitter still keeps head_light.
    hl_only = [_quad("headL", "head_light", 0.6, 2.0)] + TAILS
    plan_hl = lights.LampPlan.build(hl_only, _Place(), 0.0, fh1=True, native_optics=True)
    assert plan_hl.tri_lamp[(id(hl_only[0].subsections[0]), 0)][0] == lights.HEAD


def test_native_optics_seen_red_never_strips_real_emitters():
    """Stage 3: under native_optics=True, legacy seen='red' must never strip real Forza
    reverse_light or indicator_left/right onto TAIL (PEU_207RC_07, BMW_Z8_00, NIS_Versa_09)."""
    rev = _quad("revL", "reverse_light", 0.4, -2.0)
    ind = _quad("indL", "indicator_left", 0.7, -2.0)
    car = [rev, ind] + TAILS
    plan = lights.LampPlan.build(
        car,
        _Place(),
        0.0,
        seen=lambda _s, _u, _t: "red",
        native_optics=True,
    )
    assert plan.tri_lamp[(id(rev.subsections[0]), 0)][0] == lights.REVERSE
    assert plan.tri_lamp[(id(ind.subsections[0]), 0)][0] == lights.INDICATOR


def test_brake_ind_priority_and_cross_end_pair_entry_rescue():
    """Stage 3: BRAKE_IND pairs TAIL L+R and uses spare opposite-end slots instead of degrading
    to 0x18 (CHE_CorvetteStingray_67 on host 161), and 8-slot hosts with 9 real functions
    merge SIDELESS pairs (including BRAKE C+L and last-resort HEAD L+R: MAZ_Miata_94, BMW_2002Turbo_73)."""
    from dsfforza.formats import upvh as uv

    # Case 1: CHE_CorvetteStingray_67 pattern (2 rear slots + 6 front slots).
    corv = [
        _quad("headL", "oldhead", 0.6, 2.0),
        _quad("headR", "oldhead", -0.6, 2.0),
        _quad("tailL", "taillight2S", 0.4, -2.0),
        _quad("tailR", "taillight2S", -0.4, -2.0),
        _quad("indL", "lindtailside", 0.6, -2.0),
        _quad("indR", "rindtailside", -0.6, -2.0),
        _quad("revL", "reverse_light", 0.2, -2.0),
    ]
    places_161 = [(0.6, -2.0), (-0.6, -2.0)] + [(0.6, 2.0), (-0.6, 2.0)] * 3
    parse, uv.parse = uv.parse, lambda _data: _Upvh(len(places_161), places_161)
    try:
        plan_c = lights.LampPlan.build(corv, _Place(), 0.0, fh1=True, native_optics=True).assign(b"")
    finally:
        uv.parse = parse
    slot_types = {lid: lp.type for _, lid, lp in plan_c.slots if lp is not None}
    ind_l = plan_c.lamps[plan_c.tri_lamp[(id(corv[4].subsections[0]), 0)]]
    ind_r = plan_c.lamps[plan_c.tri_lamp[(id(corv[5].subsections[0]), 0)]]
    assert slot_types[ind_l.light_id] == 0x19 and slot_types[ind_r.light_id] == 0x1A
    assert plan_c.unlit == []

    # Case 2: MAZ_Miata_94 pattern on 8-slot host 126 (4 front + 4 rear, 9 real functions + BRAKE C+L).
    miata = [
        _quad("headL", "oldhead", 0.6, 2.0),
        _quad("headR", "oldhead", -0.6, 2.0),
        _quad("slinL", "slinlorange", 0.7, 2.0),
        _quad("slinR", "slinrorange", -0.7, 2.0),
        _quad("tailL", "taillight2S", 0.5, -2.0),
        _quad("tailR", "taillight2S", -0.5, -2.0),
        _quad("brkC", "tail_light", 0.0, -2.0),
        _quad("brkL", "tail_light", 0.5, -2.0),
        _quad("indL", "indicator_left", 0.7, -2.0),
        _quad("indR", "indicator_right", -0.7, -2.0),
        _quad("revL", "reverse_light", 0.3, -2.0),
        _quad("revR", "reverse_light", -0.3, -2.0),
    ]
    places_126 = [
        (0.6, -2.0),
        (0.6, -2.0),
        (-0.6, -2.0),
        (-0.6, -2.0),
        (0.6, 2.0),
        (-0.6, 2.0),
        (0.6, 2.0),
        (-0.6, 2.0),
    ]
    parse, uv.parse = uv.parse, lambda _data: _Upvh(len(places_126), places_126)
    try:
        plan_m = lights.LampPlan.build(miata, _Place(), 0.0, fh1=True, native_optics=True).assign(b"")
    finally:
        uv.parse = parse
    assert plan_m.unlit == [], plan_m.unlit
    assert all(l.light_id is not None for l in plan_m.lamps.values())


def test_fm4_bare_headlight_promotion_per_lod_and_detail_glass_clear():
    """Stage 3: FM4 bare-headlight promotion runs per LOD (POR_16_RSSpyder_08), sees
    detail_glass_clear covers (MER_CLKGTR_98), and never promotes passive glass (MIT_HKS_06)."""

    def _lod_quad(name: str, mat: str, x: float, z: float, lod: int) -> carbin.Section:
        verts = [
            carbin.Vertex((x - 0.1, 0.4, z), (0, 0), (0, 0), (0, 0, 1)),
            carbin.Vertex((x + 0.1, 0.4, z), (1, 0), (0, 0), (0, 0, 1)),
            carbin.Vertex((x - 0.1, 0.6, z), (0, 1), (0, 0), (0, 0, 1)),
            carbin.Vertex((x + 0.1, 0.6, z), (1, 1), (0, 0), (0, 0, 1)),
        ]
        sub = carbin.SubSection(mat, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 2, 1, 3])
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])

    # POR_16_RSSpyder_08: LOD 1 has only textured_reflector, LOD 3 has head_light.
    spyder = [
        _lod_quad("headlightL", "textured_reflector", 0.6, 2.0, 1),
        _lod_quad("headlightR", "textured_reflector", -0.6, 2.0, 1),
        _lod_quad("headlightL", "head_light", 0.6, 2.0, 3),
        _lod_quad("headlightR", "head_light", -0.6, 2.0, 3),
    ] + TAILS
    plan_s = lights.LampPlan.build(spyder, _Place(), 0.0, fh1=False, native_optics=True)
    assert (id(spyder[0].subsections[0]), 0) in plan_s.tri_lamp
    assert plan_s.tri_lamp[(id(spyder[0].subsections[0]), 0)][0] == lights.HEAD
    assert (id(spyder[2].subsections[0]), 0) in plan_s.tri_lamp

    # MER_CLKGTR_98: hooda textured_reflector behind glassLHL/RHL detail_glass_clear.
    clk = [
        _lod_quad("glassLHL", "detail_glass_clear", 0.6, 2.05, 1),
        _lod_quad("glassRHL", "detail_glass_clear", -0.6, 2.05, 1),
        _lod_quad("hooda", "textured_reflector", 0.6, 2.00, 1),
        _lod_quad("hooda", "textured_reflector", -0.6, 2.00, 1),
    ] + TAILS
    plan_clk = lights.LampPlan.build(clk, _Place(), 0.0, fh1=False, native_optics=True)
    assert plan_clk.tri_lamp[(id(clk[2].subsections[0]), 0)][0] == lights.HEAD
    assert plan_clk.tri_lamp[(id(clk[3].subsections[0]), 0)][0] == lights.HEAD

    # MIT_HKS_06: headlightL/R glass over chrome (no reflector) stays passive with zero fallback.
    hks = [_lod_quad("headlightL", "glass", 0.6, 2.0, 1), _lod_quad("headlightR", "glass", -0.6, 2.0, 1)] + TAILS
    plan_hks = lights.LampPlan.build(
        hks,
        _Place(),
        0.0,
        frozenset({id(hks[0].subsections[0]), id(hks[1].subsections[0])}),
        fh1=False,
        native_lenses=frozenset({id(hks[0].subsections[0]), id(hks[1].subsections[0])}),
        native_optics=True,
    )
    assert not any(l.function == lights.HEAD for l in plan_hks.lamps.values())
    assert plan_hks.fallback_lenses == set()
