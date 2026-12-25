"""lights.LampPlan native v4 lamp planning, UPVH assignment, and texel sampling (synthetic sections).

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


def test_bare_headlight_reflectors_promote_without_head_technique():
    # CHE_CorvetteGS_10 / DOD_RamSRT10_06: reflector bowls without a head_light technique promote;
    # MIT_HKS_06: passive glass cover alone stays passive (no head lamp).
    corvette = [
        _quad("glassLHL", "detail_glass_clear", 0.6, 2.0),
        _quad("glassRHL", "detail_glass_clear", -0.6, 2.0),
        _quad("headlightL", "textured_reflector", 0.6, 1.95),
        _quad("headlightR", "textured_reflector", -0.6, 1.95),
    ]
    assert _heads(corvette + TAILS) == [("L", True), ("R", True)]
    ram = [_quad("headlightL", "textured_reflector", 0.6, 2.0), _quad("headlightR", "textured_reflector", -0.6, 2.0)]
    assert _heads(ram + TAILS) == [("L", True), ("R", True)]
    hks = [_quad("headlightL", "glass", 0.6, 2.0), _quad("headlightR", "glass", -0.6, 2.0)]
    assert _heads(hks + TAILS) == []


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


def test_yellow_lens_classification():
    # Selective-yellow lexan (PAN_51_Esperante_05) is distinct from orange-amber turn signals.
    assert lights.yellow_lens((134, 114, 1, 162))
    assert not lights.yellow_lens(AMBER_TEXEL)
    assert not lights.yellow_lens((145, 73, 26, 164))
    assert not lights.yellow_lens(CLEAR_TEXEL)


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
    # On an FM4 LOD with no head_light emitter, body textured_reflector bowls behind headlightL/R
    # glass promote to HEAD while an unrelated reflector outside the covers stays unlit; when
    # head_light exists on the LOD, bowls stay passive.
    bowls = [_quad("body", "textured_reflector", 0.6, 1.9), _quad("body", "textured_reflector", -0.6, 1.9)]
    covers = [_quad("headlightL", "glass", 0.6, 2.0), _quad("headlightR", "glass", -0.6, 2.0)]
    other = _quad("bumperFa", "reflector", 0.0, 2.1)
    plan = lights.LampPlan.build(bowls + covers + [other] + TAILS, _Place(), 0.0)

    def lit(section):
        key = plan.tri_lamp.get((id(section.subsections[0]), 0))
        return None if key is None else (plan.lamps[key].function, plan.lamps[key].side)

    assert [lit(s) for s in bowls] == [(lights.HEAD, "L"), (lights.HEAD, "R")]
    assert lit(other) is None
    # With a head lamp technique on the LOD, passive reflectors stay unlit.
    own = [_quad("headlightL", "head_light", 0.6, 1.95), _quad("headlightR", "head_light", -0.6, 1.95)]
    plan = lights.LampPlan.build(bowls + covers + own + TAILS, _Place(), 0.0)
    assert [lit(s) for s in bowls] == [None, None]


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
    # Issue #264: a head lamp technique behind the wheelbase midpoint (the Mini 65's boot plate
    # lamp, rear `fullbeam`) is never planned as a rear head lamp.
    heads = [_quad("headlightL", "head_light", 0.6, 2.0), _quad("headlightR", "head_light", -0.6, 2.0)]
    tails = [_quad("taillightL", "tail_light", 0.6, -1.95), _quad("taillightR", "tail_light", -0.6, -1.95)]
    bulbs = [_quad("taillightL", "fullbeam", 0.6, -2.0), _quad("taillightR", "fullbeam", -0.6, -2.0)]
    plate = _quad("trunk", "oldhead", 0.0, -1.5)
    plan = lights.LampPlan.build(heads + tails + bulbs + [plate], _Place(), 0.0)
    assert sorted((l.function, l.front) for l in plan.lamps.values() if l.function == lights.HEAD) == [
        (lights.HEAD, True),
        (lights.HEAD, True),
    ]
    assert (id(plate.subsections[0]), 0) not in plan.tri_lamp
    for sec in bulbs:
        assert (id(sec.subsections[0]), 0) not in plan.tri_lamp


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


def test_fm4_centre_window_stop_is_brake_only_even_at_tail_height():
    # #512: the Cygnet's four window triangles fall below the height fallback.
    window = _quad("interior", "tail_light", 0, -1.4)
    body = _quad("body", "tail_light", 0, -2.0)
    side = _quad("interior", "tail_light", 0.6, -2.0)
    plan = lights.LampPlan.build([window, body, side, TAILS[1]], _Place(), 0.0)
    stop = plan.lamps[_lamp_of(plan, window)]
    assert stop.type == 0x02
    assert lights.lamp_level(stop.type, 4) == 0
    assert lights.lamp_level(stop.type, 6) == 1
    assert all(plan.lamps[_lamp_of(plan, s)].type == 0x18 for s in (body, side, TAILS[1]))


def test_fm4_cabin_bar_is_split_before_window_stop_classification():
    bar = _box("interior", "tail_light", -0.65, 0.65, 0.42, 0.62, -2.0)
    plan = lights.LampPlan.build([bar, *TAILS], _Place(), 0.0)
    assert {key[:2] for key in plan.tri_lamp.values()} == {(lights.TAIL, "L"), (lights.TAIL, "R")}


def test_fh1_brake_only_tail_lamps_are_stop_lamps():
    # #422 item 3, #430: on FH1 cars, Forza's lamp states decide. `tail_light` glows only when
    # braking (BrakeColor x brake), so its pieces are stop lamps (0x02) at the centre and the sides
    # alike; `taillightst` and `taillight2S` glow while running and stay tail lamps (0x18).
    # Passive `detail_glass_red` covers stay out of `tri_lamp`.
    stop = _box("trunk", "tail_light", -0.12, 0.12, 0.88, 0.91, -2.2)
    side = _box("taillightL", "tail_light", 0.57, 0.76, 0.69, 0.78, -2.2)
    running = _box("taillightR", "taillight2S", -0.78, -0.57, 0.67, 0.80, -2.2)
    over_stop = _box("glassLTL", "detail_glass_red", 0.56, 0.79, 0.66, 0.81, -2.21)
    over_running = _box("glassRTL", "detail_glass_red", -0.79, -0.56, 0.66, 0.81, -2.21)
    car = [stop, side, running, over_stop, over_running]
    plan = lights.LampPlan.build(car, _Place(), 0.0, fh1=True)
    got = {s.name: (_lamp_of(plan, s)[:2] if _lamp_of(plan, s) else None) for s in car}
    assert got == {
        "trunk": (lights.BRAKE, "C"),
        "taillightL": (lights.BRAKE, "L"),
        "taillightR": (lights.TAIL, "R"),
        "glassLTL": None,
        "glassRTL": None,
    }, got
    types = {plan.lamps[_lamp_of(plan, s)].type for s in (stop, side)}
    assert types == {0x02}, types
    # FM4 cars keep the height rule: the side tail_light pieces stay tail lamps, the centre one
    # 0.1 m above them is the high stop lamp (#512).
    plan = lights.LampPlan.build(car, _Place(), 0.0)
    assert _lamp_of(plan, side)[0] == lights.TAIL and _lamp_of(plan, stop)[0] == lights.BRAKE
    assert _lamp_of(plan, over_stop) is None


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


def _sampler_reference(atlases):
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
        got = lights.texel_sampler(atlases)
        want = _sampler_reference(atlases)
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
    # Amber corner reflectors (even with alpha=0) and reflectors behind amber textured covers
    # (lights_glass / lights_gls_noemit) must NOT be promoted to white headlights by
    # _bare_head_units, while white bowls behind untextured plain glass (even when plain glass UVs
    # land on red Lights texels) stay headlights on bare-headlight FM4 LODs.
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

    # Case 1: amber corner reflector (a=0) + orange lights_glass at x=±0.72 skipped by _bare_head_units
    m635 = [
        _sec("headlightL", [("reflector", 0.72, 1.98), ("lights_glass", 0.72, 2.02)]),
        _sec("headlightR", [("reflector", -0.72, 1.98), ("lights_glass", -0.72, 2.02)]),
    ] + TAILS
    tex_m635 = {}
    for s in m635[:2]:
        tex_m635[id(s.subsections[0])] = (202, 107, 31, 0)  # amber reflector with alpha=0
        tex_m635[id(s.subsections[1])] = (156, 63, 5, 216)  # orange lights_glass cover
    got_m635 = lights._bare_head_units(m635, _Place(), 0.0, [], texel=lambda _s, u, _t: tex_m635.get(id(u)))
    assert got_m635 == [], got_m635

    # Case 2: clear lights_glass cover over an amber body/reflector with a silver rim triangle
    e36 = [
        _sec("glassLHL", [("lights_glass", 0.72, 2.02)]),
        _sec("glassRHL", [("lights_glass", -0.72, 2.02)]),
        _sec("body", [("reflector", 0.72, 1.98), ("reflector", -0.72, 1.98)]),
    ] + TAILS
    e36_refl_l, e36_refl_r = e36[2].subsections[0], e36[2].subsections[1]

    def _tex_e36(_s, u, tri):
        if u in (e36[0].subsections[0], e36[1].subsections[0]):
            return (123, 123, 123, 60)
        if u in (e36_refl_l, e36_refl_r):
            # One triangle is bright amber, the second is a pale chrome rim highlight: mean stays amber.
            return (240, 90, 20, 255) if tri[0] == u.indices[0] else (190, 185, 180, 255)
        return None

    plan_e36 = lights.LampPlan.build(e36, _Place(), 0.0, texel=_tex_e36)
    e36_head_subs = {sid for (sid, _k), key in plan_e36.tri_lamp.items() if key[0] == lights.HEAD}
    assert e36_head_subs == set(), e36_head_subs

    # Case 3: white textured_reflector behind untextured plain glass whose UVs hit red texels
    stang = [
        _sec("headlightL", [("glass", 0.65, 2.05)]),
        _sec("headlightR", [("glass", -0.65, 2.05)]),
        _sec("body", [("textured_reflector", 0.65, 2.00), ("textured_reflector", -0.65, 2.00)]),
    ] + TAILS
    tex_stang = {
        id(stang[0].subsections[0]): (165, 22, 20, 190),  # plain glass UVs on red texels must NOT skip
        id(stang[1].subsections[0]): (165, 22, 20, 190),
        id(stang[2].subsections[0]): (138, 135, 151, 255),  # white reflector bowl
        id(stang[2].subsections[1]): (138, 135, 151, 255),
    }
    plan_stang = lights.LampPlan.build(stang, _Place(), 0.0, texel=lambda _s, u, _t: tex_stang.get(id(u)))
    stang_head_subs = {sid for (sid, _k), key in plan_stang.tri_lamp.items() if key[0] == lights.HEAD}
    assert stang_head_subs == {id(stang[2].subsections[0]), id(stang[2].subsections[1])}, stang_head_subs


def test_native_optics_passive_layers_never_steal_slots():
    """Passive detail_glass_*, lights_glass, glass, textured_reflector, and reflector never
    create emitting lamps or steal UPVH slots (#563, #275)."""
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
        plan = lights.LampPlan.build(car, _Place(), 0.0, fh1=True, native_lenses=native).assign(b"")
    finally:
        uv.parse = parse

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
    """FH1 linred/rinred -> red INDICATOR (0x04/0x05), slin*orange -> DRL_IND (0x14/0x15),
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
    plan = lights.LampPlan.build(car, _Place(), 0.0, fh1=True)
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
    plan_hl = lights.LampPlan.build(hl_only, _Place(), 0.0, fh1=True)
    assert plan_hl.tri_lamp[(id(hl_only[0].subsections[0]), 0)][0] == lights.HEAD


def test_real_emitters_never_reclassified_by_red_texels():
    """Real Forza reverse_light and indicator_left/right keep their emitting technique even on red
    texels (PEU_207RC_07, BMW_Z8_00, NIS_Versa_09)."""
    rev = _quad("revL", "reverse_light", 0.4, -2.0)
    ind = _quad("indL", "indicator_left", 0.7, -2.0)
    car = [rev, ind] + TAILS
    plan = lights.LampPlan.build(car, _Place(), 0.0, texel=lambda _s, _u, _t: RED_TEXEL)
    assert plan.tri_lamp[(id(rev.subsections[0]), 0)][0] == lights.REVERSE
    assert plan.tri_lamp[(id(ind.subsections[0]), 0)][0] == lights.INDICATOR


def test_brake_ind_priority_and_cross_end_pair_entry_rescue():
    """BRAKE_IND pairs TAIL L+R and uses spare opposite-end slots instead of degrading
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
        plan_c = lights.LampPlan.build(corv, _Place(), 0.0, fh1=True).assign(b"")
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
        plan_m = lights.LampPlan.build(miata, _Place(), 0.0, fh1=True).assign(b"")
    finally:
        uv.parse = parse
    assert plan_m.unlit == [], plan_m.unlit
    assert all(l.light_id is not None for l in plan_m.lamps.values())


def test_fm4_bare_headlight_promotion_per_lod_and_detail_glass_clear():
    """FM4 bare-headlight promotion runs per LOD (POR_16_RSSpyder_08), sees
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
    plan_s = lights.LampPlan.build(spyder, _Place(), 0.0, fh1=False)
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
    plan_clk = lights.LampPlan.build(clk, _Place(), 0.0, fh1=False)
    assert plan_clk.tri_lamp[(id(clk[2].subsections[0]), 0)][0] == lights.HEAD
    assert plan_clk.tri_lamp[(id(clk[3].subsections[0]), 0)][0] == lights.HEAD

    # MIT_HKS_06: headlightL/R glass over chrome (no reflector) stays passive.
    hks = [_lod_quad("headlightL", "glass", 0.6, 2.0, 1), _lod_quad("headlightR", "glass", -0.6, 2.0, 1)] + TAILS
    plan_hks = lights.LampPlan.build(
        hks,
        _Place(),
        0.0,
        fh1=False,
        native_lenses=frozenset({id(hks[0].subsections[0]), id(hks[1].subsections[0])}),
    )
    assert not any(l.function == lights.HEAD for l in plan_hks.lamps.values())


def test_position_lamps_preserve_technique_colour():
    """Issue #1046: explicit TECHNIQUE_COLOUR entries for POSITION lamps (slorange, drlorange,
    drlred) must not be overwritten with WHITE (front) / RED (rear)."""
    car = [
        _quad("front_slo", "slorange", 0.7, 2.0),
        _quad("rear_slo", "slorange", 0.7, -2.0),
        _quad("front_drlo", "drlorange", -0.7, 2.0),
        _quad("rear_drlo", "drlorange", -0.7, -2.0),
        _quad("front_drlr", "drlred", 0.3, 2.0),
        _quad("rear_drlr", "drlred", 0.3, -2.0),
        _quad("front_drlw", "drlwhite", -0.3, 2.0),
        _quad("rear_drlw", "drlwhite", -0.3, -2.0),
    ]
    plan = lights.LampPlan.build(car, _Place(), 0.0, fh1=True)

    def colour_of(sec):
        key = plan.tri_lamp[(id(sec.subsections[0]), 0)]
        return plan.lamps[key].colour

    assert colour_of(car[0]) == lights.AMBER  # front slorange
    assert colour_of(car[1]) == lights.AMBER  # rear slorange
    assert colour_of(car[2]) == lights.AMBER  # front drlorange
    assert colour_of(car[3]) == lights.AMBER  # rear drlorange
    assert colour_of(car[4]) == lights.RED  # front drlred
    assert colour_of(car[5]) == lights.RED  # rear drlred
    assert colour_of(car[6]) == lights.WHITE  # front drlwhite (fallback)
    assert colour_of(car[7]) == lights.RED  # rear drlwhite (fallback)
