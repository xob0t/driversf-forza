"""Traffic lamp assemblies across independent full-entry detail masks."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from tests.test_lights import _quad

from dsfforza.convert.forza2dsf.car import ForzaCar
from dsfforza.convert.forza2dsf.lamp_lods import draw_body, traffic_lamps


def _car():
    body = []
    for side, x in (("L", 1), ("R", -1)):
        for name, material in (("taillight" + side, "tail_light"), ("glass" + side + "TL", "lights_glass")):
            section = _quad(name, material, x, -2)
            (sub,) = section.subsections
            section.subsections.extend([replace(sub, lod=2), replace(sub, lod=3, material="textured_reflector")])
            body.append(section)
    return ForzaCar("test", Path(), body, body, [])


def test_missing_traffic_lamps_use_nearest_complete_pair():
    car = _car()
    restored = traffic_lamps(car, {3, 4, 5}, Mock())
    assert draw_body(restored.body, traffic=False) == car.body
    for before, after in zip(car.body, draw_body(restored.body, traffic=True), strict=True):
        assert [u.lod for u in before.subsections] == [1, 2, 3]
        assert [u.lod for u in after.subsections] == [1, 2, 3, 4, 5]
        assert after.subsections[0] is before.subsections[0]
        assert after.lod_vertices is before.lod_vertices
        for u in after.subsections[2:]:
            assert u.material == before.subsections[1].material
            assert u.indices is before.subsections[1].indices
            assert u.uv_transform == before.subsections[1].uv_transform


def test_emitter_moved_to_other_section_is_already_present():
    car = _car()
    for material in ("tail_light", "tail_light2", "tail_light_on", "reverse_light"):
        car.body[1].subsections[-1].material = material
        assert traffic_lamps(car, {3, 4, 5}, Mock()) is car


def test_ambiguous_housing_pair_is_left_alone():
    car = _car()
    car.body.append(replace(car.body[0], name="TailLightL"))
    assert traffic_lamps(car, {3, 4, 5}, Mock()) is car


def test_central_stop_does_not_hide_missing_sides_but_a_body_lamp_does():
    for x in (0, 1):
        car = _car()
        extra = _quad("trunk", "tail_light", x, -2)
        extra.subsections[0].lod = 3
        car.body.append(extra)
        result = traffic_lamps(car, {3, 4, 5}, Mock())
        assert (result is car) == (x == 1)
        assert draw_body(result.body, traffic=True)[-1] is extra


def test_missing_cover_or_lod_zero_cannot_supply_an_assembly():
    car = _car()
    car.body[-1].subsections = [replace(car.body[-1].subsections[0], lod=0)]
    assert traffic_lamps(car, {3, 4, 5}, Mock()) is car
    car.body.pop()
    assert traffic_lamps(car, {3, 4, 5}, Mock()) is car


def test_headlight_with_a_coarse_bowl_keeps_existing_binding():
    car = _car()
    for s in car.body:
        s.name = s.name.replace("taillight", "headlight").replace("TL", "HL")
        if s.name.startswith("headlight"):
            s.subsections[1].material = "head_light"
    assert traffic_lamps(car, {3, 4, 5}, Mock()) is car
    for s in car.body:
        if s.name.startswith("headlight"):
            s.subsections.pop()
    assert traffic_lamps(car, {3, 4, 5}, Mock()).body[0].subsections[-1].material == "head_light"
