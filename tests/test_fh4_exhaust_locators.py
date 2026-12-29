"""Tests for authoritative FH4 `Locators.xml` stock exhaust tip extraction and placement."""

from __future__ import annotations

import io
import math
import zipfile
from types import SimpleNamespace

from dsfforza.convert import exhaust
from dsfforza.convert.fh4.locators import exhaust_locators, pitch_exhaust_locators
from dsfforza.convert.forza2dsf import Placement
from dsfforza.convert.forza2dsf.car import BodySections, ExhaustLocator
from dsfforza.formats import carbin


def _zip_with(members: dict[str, bytes]) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    buf.seek(0)
    return zipfile.ZipFile(buf, "r")


def _locator_xml(entries: list[str]) -> bytes:
    body = "\n".join(entries)
    return f'<CarLocators Version="2">\n{body}\n</CarLocators>\n'.encode()


def _loc_block(
    name: str,
    pos: tuple[float, float, float],
    r3: tuple[float, float, float] = (0.0, 0.0, -1.0),
    *,
    part_type: str = "CarBody",
    upgrade_level: int = 4294967295,
    part_id: int = -1,
    parent_upgrade_id: int = -1,
    bone: str = "<root>",
) -> str:
    px, py, pz = pos
    rx, ry, rz = r3
    return (
        '  <Locator Version="3">\n'
        f'    <Name value="{name}"/>\n'
        f'    <SceneTransform value._11="-1.0" value._12="0.0" value._13="0.0" value._14="0.0" '
        f'value._21="0.0" value._22="1.0" value._23="0.0" value._24="0.0" '
        f'value._31="{rx}" value._32="{ry}" value._33="{rz}" value._34="0.0" '
        f'value._41="{px}" value._42="{py}" value._43="{pz}" value._44="1.0"/>\n'
        f'    <AttachToBone BoneName="{bone}" Snap="0"/>\n'
        f'    <UpgradeInfo IsUpgradable="1" PartType="{part_type}" UpgradeLevel="{upgrade_level}" '
        f'PartId="{part_id}" ParentUpgradeId="{parent_upgrade_id}"/>\n'
        "  </Locator>"
    )


def _scene(ordinal: int, upgradable: dict[str, list[tuple[int, bool, bool]]] | None = None):
    parts = []
    for type_name, rows in (upgradable or {}).items():
        upgrades = {
            uid: SimpleNamespace(id=uid, is_stock=int(is_stock), parent_is_stock=int(parent_is_stock))
            for uid, is_stock, parent_is_stock in rows
        }
        parts.append(SimpleNamespace(get_type_name=lambda n=type_name: n, upgrades=upgrades))
    return SimpleNamespace(ordinal=ordinal, upgradable_parts=parts)


def _section(name: str, tris: list[tuple]) -> carbin.Section:
    verts, idx = [], []
    for tri in tris:
        for p in tri:
            idx.append(len(verts))
            verts.append(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)))
    sub = carbin.SubSection("chrome", 1, 4, (0, 1, 0, 1, 0, 1, 0, 1), idx)
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def _tube(centre, radius, z0, z1, n=12) -> list[tuple]:
    tris = []
    for k in range(n):
        ring = []
        for a in (2 * math.pi * k / n, 2 * math.pi * (k + 1) / n):
            u, v = radius * math.cos(a), radius * math.sin(a)
            for t in (z0, z1):
                ring.append((centre[0] + u, centre[1] + v, t))
        a0, a1, b0, b1 = ring
        tris += [(a0, a1, b0), (b0, a1, b1)]
    return tris


def _box_body() -> carbin.Section:
    tris = []
    for z in (-2.0, 2.0):
        for x in (-0.9, 0.0, 0.9):
            for y in (0.0, 0.6, 1.2):
                tris.append(((x, y, z), (x + 0.01, y, z), (x, y + 0.01, z)))
    return _section("body", tris)


def test_parse_stock_locators_handles_unescaped_root_and_filters_names():
    # Includes raw `<root>`, Audio_Exhaust (ignored), orphaned L/R (JAG_Etype_61, ignored),
    # and mixed-case numbered carLocator_Exhaust_<N> entries.
    xml = _locator_xml(
        [
            _loc_block("Audio_Exhaust", (0.0, 0.2, -2.2)),
            _loc_block("carLocator_exhaustL", (-0.10, 0.13, -2.15), (0.0, 0.0, 1.0)),
            _loc_block("carLocator_exhaustR", (0.09, 0.12, -2.14), (0.0, 0.0, 1.0)),
            _loc_block("carLocator_Exhaust_001", (-0.4255, 0.8159, 1.1314), (-0.21, 0.91, -0.36)),
            _loc_block("carLocator_exhaust_002", (0.4369, 0.8130, 1.1145), (0.26, 0.89, -0.38)),
        ]
    )
    with _zip_with({"Locators.xml": xml}) as z:
        locs = exhaust_locators(z, _scene(100))
    assert len(locs) == 2
    # FH4 scene (+z front) -> ForzaCar (-z front): (x, y, -z)
    assert locs[0].position == (-0.4255, 0.8159, -1.1314)
    assert locs[1].position == (0.4369, 0.8130, -1.1145)
    # Direction is normalized and Z-negated into ForzaCar space.
    n0 = math.sqrt(0.21**2 + 0.91**2 + 0.36**2)
    assert math.isclose(locs[0].direction[0], -0.21 / n0, abs_tol=1e-9)
    assert math.isclose(locs[0].direction[1], 0.91 / n0, abs_tol=1e-9)
    assert math.isclose(locs[0].direction[2], 0.36 / n0, abs_tol=1e-9)

    # Placement(dy, dz) maps (-x, y + dy, -z + dz), recovering DSF (-x_fh4, y_fh4 + dy, z_fh4 + dz).
    place = Placement(dy=-0.1, dz=0.05)
    tips = exhaust.find_tips([], place, locators=locs)
    assert len(tips) == 2
    # Sorted by DSF x: loc[1] has x_dsf = -0.4369, loc[0] has x_dsf = +0.4255.
    assert math.isclose(tips[0].centre[0], -0.4369, abs_tol=1e-6)
    assert math.isclose(tips[0].centre[1], 0.7130, abs_tol=1e-6)
    assert math.isclose(tips[0].centre[2], 1.1645, abs_tol=1e-6)
    assert tips[0].direction[0] < 0 and tips[0].direction[1] > 0.85 and tips[0].direction[2] < 0
    assert math.isclose(tips[1].centre[0], 0.4255, abs_tol=1e-6)
    assert tips[1].direction[0] > 0 and tips[1].direction[1] > 0.85 and tips[1].direction[2] < 0


def test_upgrade_filtering_matches_carscene_stock_part_ids():
    # Models LAN_DeltaS4_86 (widebody kit stock bumper has UpgradeLevel=0 but parent_is_stock=0)
    # and BEN_ContinentalGTS_13 (SideSkirts upgrade shares an ID with another stock part).
    sc = _scene(
        1661,
        {
            "RearBumper": [
                (1661000, True, True),
                (1661001, True, False),  # widebody stock bumper: must be rejected
                (1661002, False, True),  # aftermarket bumper: must be rejected
            ],
            "SideSkirts": [
                (1661000, True, True),
                (1661001, False, True),
            ],
            "ChassisStiffness": [
                (1661001, True, True),  # same numeric ID on a different part type
            ],
        },
    )
    xml = _locator_xml(
        [
            _loc_block(
                "carLocator_Exhaust_001",
                (0.356, 0.078, -2.086),
                part_type="RearBumper",
                upgrade_level=0,
                part_id=1661000,
                parent_upgrade_id=1661000,
            ),
            _loc_block(
                "carLocator_Exhaust_002",
                (-0.396, 0.220, -2.031),
                part_type="RearBumper",
                upgrade_level=0,
                part_id=1661001,
                parent_upgrade_id=1661001,
            ),
            _loc_block(
                "carLocator_Exhaust_003",
                (0.997, 0.061, -0.159),
                part_type="SideSkirts",
                upgrade_level=1,
                part_id=1661001,
                parent_upgrade_id=1661000,
            ),
            _loc_block(
                "carLocator_Exhaust_004",
                (-0.500, 0.100, -2.100),
                part_type="RearBumper",
                upgrade_level=1,
                part_id=1661002,
                parent_upgrade_id=1661000,
            ),
        ]
    )
    with _zip_with({"Locators.xml": xml}) as z:
        locs = exhaust_locators(z, sc)
    assert len(locs) == 1
    assert locs[0].position == (0.356, 0.078, 2.086)


def test_carbody_stock_id_fallback_when_no_widebody_upgrade():
    # Models FIA_X19_75 / VW_GTIVR6_98 / for_focusrs_03 / ope_manta400_84:
    # no CarBody entry in scene.upgradable_parts, stock PartId == ordinal * 1000.
    sc = _scene(1579, {"FrontBumper": [(1579000, True, True)]})
    xml = _locator_xml(
        [
            _loc_block(
                "carLocator_Exhaust_001",
                (-0.486, 0.071, -1.581),
                part_type="CarBody",
                upgrade_level=0,
                part_id=1579000,
                parent_upgrade_id=-1,
            ),
            _loc_block(
                "carLocator_Exhaust_002",
                (0.486, 0.071, -1.581),
                part_type="CarBody",
                upgrade_level=1,
                part_id=1579001,
                parent_upgrade_id=-1,
            ),
        ]
    )
    with _zip_with({"Locators.xml": xml}) as z:
        locs = exhaust_locators(z, sc)
    assert len(locs) == 1
    assert locs[0].position == (-0.486, 0.071, 1.581)


def test_rake_pitch_transforms_position_and_direction_consistently():
    theta = 0.05
    y_piv, mid_z = 0.3, -0.1
    loc = ExhaustLocator((0.4, 0.2, 2.1), (0.0, 0.0, 1.0))
    (pitched,) = pitch_exhaust_locators([loc], y_piv, mid_z, theta)
    c, s = math.cos(theta), math.sin(theta)
    assert math.isclose(pitched.position[0], 0.4)
    assert math.isclose(pitched.position[1], y_piv + (0.2 - y_piv) * c + (2.1 - mid_z) * s)
    assert math.isclose(pitched.position[2], mid_z - (0.2 - y_piv) * s + (2.1 - mid_z) * c)
    assert math.isclose(pitched.direction[1], s)
    assert math.isclose(pitched.direction[2], c)


def test_cap_gt4_locators_is_symmetric_and_deterministic():
    # 8 side-bank pipes (like AUD_TypeD_39 / HOT_BoneShaker_11): 4 left, 4 right.
    locs = [
        ExhaustLocator((side * 0.65, 0.15, -z), (side * 0.85, 0.0, 0.52))
        for side in (-1.0, 1.0)
        for z in (0.25, 0.37, 0.48, 0.60)
    ]
    tips = exhaust.find_tips([], Placement(0.0, 0.0), locators=locs)
    assert len(tips) == exhaust.MAX_MARKERS == 4
    left = [t for t in tips if t.centre[0] < 0]
    right = [t for t in tips if t.centre[0] > 0]
    assert len(left) == 2 and len(right) == 2
    assert sorted(round(t.centre[2], 3) for t in left) == [0.25, 0.6]
    assert sorted(round(t.centre[2], 3) for t in right) == [0.25, 0.6]

    # 9 pipes (3 left, 3 centre, 3 right — like QUA_RegaliaTypeD_23): keeps mirror pair on each side.
    regalia = [
        ExhaustLocator((-1.25, 0.76, 2.93), (0.0, 0.27, 0.96)),
        ExhaustLocator((-1.23, 0.93, 2.96), (0.0, 0.27, 0.96)),
        ExhaustLocator((-1.19, 1.11, 2.96), (0.0, 0.27, 0.96)),
        ExhaustLocator((-0.08, 0.36, 3.31), (0.0, 0.0, 1.0)),
        ExhaustLocator((0.0, 0.36, 3.32), (0.0, 0.0, 1.0)),
        ExhaustLocator((0.08, 0.36, 3.31), (0.0, 0.0, 1.0)),
        ExhaustLocator((1.19, 1.11, 2.96), (0.0, 0.27, 0.96)),
        ExhaustLocator((1.23, 0.93, 2.96), (0.0, 0.27, 0.96)),
        ExhaustLocator((1.25, 0.76, 2.93), (0.0, 0.27, 0.96)),
    ]
    rtips = exhaust.find_tips([], Placement(0.0, 0.0), locators=regalia)
    assert len(rtips) == 4
    assert [round(t.centre[0], 2) for t in rtips] == [-1.19, -0.08, 0.08, 1.19]


def test_body_sections_carries_locators_and_does_not_trigger_twin_split():
    # BodySections is a list subclass so hierarchy_gen._detect_exhausts(car.body, place)
    # picks up authoritative locators without passing car.scene explicitly.
    loc = ExhaustLocator((-0.5, 0.2, 2.1), (0.0, 0.0, 1.0))
    body = BodySections([_box_body()], exhaust_locators=(loc,))
    assert isinstance(body, list)
    tips = exhaust.find_tips(body, Placement(0.0, 0.0))
    assert len(tips) == 1
    assert tips[0].centre == (0.5, 0.2, -2.1)
    assert tips[0].size == (0.0, 0.0)
    # Zero-sized point locators must NOT count as wide twin-tip housings in _twins / targets.
    assert exhaust._twins(tips) == 0


def test_fail_closed_falls_back_to_geometric_detector():
    geom_body = [_box_body(), _section("exhaustLa", _tube((0.45, 0.2), 0.04, 1.6, 2.1))]
    place = Placement(0.0, 0.0)
    expected = exhaust.find_tips(geom_body, place)
    assert len(expected) == 1

    # Missing Locators.xml
    with _zip_with({"other.xml": b"<x/>"}) as z:
        assert exhaust_locators(z, _scene(1)) == []

    # Malformed XML
    with _zip_with({"Locators.xml": b"<CarLocators><broken"}) as z:
        assert exhaust_locators(z, _scene(1)) == []

    # Missing CarScene
    xml_ok = _locator_xml([_loc_block("carLocator_Exhaust_001", (0.4, 0.2, -2.1))])
    with _zip_with({"Locators.xml": xml_ok}) as z:
        assert exhaust_locators(z, None) == []

    # Non-finite coordinates in XML -> fails closed to []
    xml_nan = _locator_xml([_loc_block("carLocator_Exhaust_001", (float("nan"), 0.2, -2.1))])
    with _zip_with({"Locators.xml": xml_nan}) as z:
        assert exhaust_locators(z, _scene(1)) == []

    # Zero-length direction vector in XML -> fails closed to []
    xml_zero = _locator_xml([_loc_block("carLocator_Exhaust_001", (0.4, 0.2, -2.1), (0.0, 0.0, 0.0))])
    with _zip_with({"Locators.xml": xml_zero}) as z:
        assert exhaust_locators(z, _scene(1)) == []

    # Non-finite / zero-dir ExhaustLocator passed directly to find_tips -> falls back to geometric tips
    bad_locs = (ExhaustLocator((float("inf"), 0.2, 2.1), (0.0, 0.0, 1.0)),)
    assert exhaust.find_tips(geom_body, place, locators=bad_locs) == expected
    zero_dir_locs = (ExhaustLocator((0.4, 0.2, 2.1), (0.0, 0.0, 0.0)),)
    assert exhaust.find_tips(geom_body, place, locators=zero_dir_locs) == expected
    # Empty locators (e.g. Xbox or locator-free car) -> geometric path unchanged
    assert exhaust.find_tips(geom_body, place, locators=()) == expected
