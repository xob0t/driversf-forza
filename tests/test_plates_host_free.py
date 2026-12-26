"""Host-free DSF licence plate specification and native mesh synthesis (Part of #903)."""

from __future__ import annotations

import math
import struct
from types import SimpleNamespace

import numpy as np

from dsfforza.convert import plates as P
from dsfforza.formats import carbin
from dsfforza.formats import vehicle_mesh as vm


def _unpack_stride32(raw: bytes) -> list[dict]:
    """Decode stride-32 DSF vertex records into positions, sky, UV0, UV1, s9, s5, s12."""
    assert len(raw) % P.PLATE_STRIDE == 0
    out = []
    for off in range(0, len(raw), P.PLATE_STRIDE):
        px, py, pz, pw = struct.unpack_from("<4h", raw, off)
        u0, v0, u1, v1 = struct.unpack_from("<4e", raw, off + 8)
        s9 = struct.unpack_from("<4B", raw, off + 16)
        s5 = struct.unpack_from("<4B", raw, off + 20)
        cx, cy, cz, cw = struct.unpack_from("<4e", raw, off + 24)
        out.append(
            {
                "pos": (px * vm.POSITION_SCALE, py * vm.POSITION_SCALE, pz * vm.POSITION_SCALE),
                "sky": pw / 4096.0,
                "uv0": (float(u0), float(v0)),
                "uv1": (float(u1), float(v1)),
                "s9": s9,
                "s5": s5,
                "s12": (float(cx), float(cy), float(cz), float(cw)),
            }
        )
    return out


def _decode_s5_normal(b0: int, b1: int) -> tuple[float, float, float]:
    """Invert DSF vertex shader spherical normal decoding (GPCH 15, Vehicles_Functions.hlsl:567)."""
    polar = b0 / 255.0 * (2.0 * math.pi) - math.pi
    az = b1 / 255.0 * (2.0 * math.pi) - math.pi
    return (math.sin(polar) * math.sin(az), math.cos(polar), math.sin(polar) * math.cos(az))


def _box_car_body() -> list[carbin.Section]:
    """Synthetic Forza-space car body with flat front bumper and recessed rear boot pocket."""

    # Remember Placement(dy=0, dz=0): DSF (-x, y, -z) <-> Forza (x, y, z).
    # So Forza -z is DSF +z (front), and Forza +z is DSF -z (rear).
    def make_section(name: str, material: str, quads: list[tuple[float, float, float, float, float]]) -> carbin.Section:
        verts: list[carbin.Vertex] = []
        idx: list[int] = []
        for x0, x1, y0, y1, z in quads:
            base = len(verts)
            nrm = (0.0, 0.0, -1.0) if z < 0 else (0.0, 0.0, 1.0)
            for p in ((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)):
                verts.append(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), nrm, b"\x60\x00\x00\x00"))
            idx.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        sub = carbin.SubSection(material, 1, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), idx)
        return carbin.Section(name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, verts, [sub], 3)

    # Front bumper face at Forza z = -2.0 (DSF z = +2.0), y in 0.15..0.85
    front = make_section("bumperFa", "body", [(-0.75, 0.75, 0.15, 0.85, -2.0)])
    # Rear trunk face at Forza z = +2.0 (DSF z = -2.0) with a 0.50 x 0.18 m pocket recessed 2 cm (Forza z = +1.98)
    rear_pocket_quads = [
        (-0.25, 0.25, 0.55, 0.73, 1.98),  # pocket floor
        (-0.75, 0.75, 0.73, 1.15, 2.00),  # upper wall
        (-0.75, 0.75, 0.20, 0.55, 2.00),  # lower wall
        (-0.75, -0.25, 0.55, 0.73, 2.00),  # side wall
        (0.25, 0.75, 0.55, 0.73, 2.00),  # side wall
    ]
    rear = make_section("trunk", "body", rear_pocket_quads)
    return [front, rear]


def test_standard_plates_defaults_and_validation():
    hp = P.standard_plates()
    assert set(hp.plates) == {"front", "rear"}
    assert hp.body_y == (0.0, 1.0)
    assert hp.plates["front"].size == P.STANDARD_PLATE_SIZE["front"]
    assert hp.plates["rear"].size == P.STANDARD_PLATE_SIZE["rear"]
    assert hp.plates["front"].centre[1] == P.STANDARD_PLATE_REL_Y["front"]
    assert hp.plates["rear"].centre[1] == P.STANDARD_PLATE_REL_Y["rear"]
    assert hp.plates["front"].tilt == 0.0 and hp.plates["rear"].tilt == 0.0

    rear_only = P.standard_plates(ends=("rear",))
    assert set(rear_only.plates) == {"rear"}

    try:
        P.standard_plates(ends=("side",))
    except ValueError:
        pass
    else:
        raise AssertionError("accepted invalid plate end")


def test_plan_and_apply_host_none_uses_standard_plates_without_donor():
    body = _box_car_body()
    place = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    car = SimpleNamespace(body=body)

    new_body, pp = P.apply(car, place, 0.0, host=None, log=lambda *_a: None)
    by_end = {p.end: p for p in pp.plates}
    assert set(by_end) == {"front", "rear"}
    assert pp.report["plates"]["front"]["host"]["spec"] == "standard"
    assert pp.report["plates"]["rear"]["host"]["spec"] == "standard"

    # Rear finds the recessed pocket in trunk; front sits flat on bumperFa with standard DSF size.
    assert by_end["rear"].source == "pocket" and by_end["rear"].surface == "trunk"
    assert abs(by_end["rear"].centre[1] - 0.64) < 0.015
    assert by_end["front"].surface == "bumperFa"
    assert abs(by_end["front"].size[0] - P.STANDARD_PLATE_SIZE["front"][0]) < 1e-4
    assert abs(by_end["front"].size[1] - P.STANDARD_PLATE_SIZE["front"][1]) < 1e-4
    # Two synthetic sections appended.
    assert len(new_body) == len(body) + 2
    assert {s.name for s in new_body[-2:]} == {"bumperFa_plate_front", "trunk_plate_rear"}


def test_host_free_plan_is_invariant_to_rigid_placement_shift():
    body = _box_car_body()
    p0 = SimpleNamespace(dy=0.0, dz=0.0, point=lambda p: (-p[0], p[1], -p[2]))
    p1 = SimpleNamespace(dy=0.35, dz=-0.12, point=lambda p: (-p[0], p[1] + 0.35, -p[2] - 0.12))

    pp0 = P.plan(body, p0, 0.0, None, [1], log=lambda *_a: None)
    pp1 = P.plan(body, p1, 0.35, None, [1], log=lambda *_a: None)
    m0 = {p.end: p for p in pp0.plates}
    m1 = {p.end: p for p in pp1.plates}
    assert set(m0) == set(m1) == {"front", "rear"}
    for end in ("front", "rear"):
        assert m0[end].source == m1[end].source
        assert m0[end].surface == m1[end].surface
        assert abs(m1[end].centre[0] - m0[end].centre[0]) < 1e-6
        assert abs((m1[end].centre[1] - 0.35) - m0[end].centre[1]) < 1e-6
        assert abs(m1[end].size[0] - m0[end].size[0]) < 1e-6
        assert abs(m1[end].size[1] - m0[end].size[1]) < 1e-6


def test_synthesize_plate_mesh_flat_and_bent_encoding_and_winding():
    for end, bend, exterior in (
        ("front", 0.0, False),
        ("rear", 0.0, True),
        ("front", 0.15, False),
        ("rear", 0.12, True),
    ):
        plate = P.Plate(
            end=end,
            centre=(0.0, 0.42),
            size=P.STANDARD_PLATE_SIZE[end],
            tilt=0.08 if end == "rear" else -0.05,
            depth=-2.05,
            source="pocket" if end == "rear" else "flat",
            surface="bumperRa" if end == "rear" else "bumperFa",
            bend=bend,
        )
        s9 = (16, 18, 0, 1) if end == "front" else (20, 24, 0, 1)
        mesh = P.synthesize_plate_mesh(plate, exterior=exterior, s9=s9)

        assert mesh.end == end
        assert mesh.material == (P.PLATE_MATERIAL_EXTERIOR if exterior else P.PLATE_MATERIAL_FULL)
        assert mesh.atlas_texture == P.PLATE_ATLAS_TEXTURE
        assert mesh.stride == 32
        assert mesh.vdcl == P.PLATE_VDCL

        expected_verts = 6 if bend else 4
        expected_tris = 4 if bend else 2
        assert mesh.vertex_count == expected_verts
        assert len(mesh.vertices) == expected_verts * 32
        assert len(mesh.indices) == expected_tris * 3 * 2

        verts = _unpack_stride32(mesh.vertices)
        indices = struct.unpack(f"<{expected_tris * 3}H", mesh.indices)

        # Verify s0, s8 (UV0 + UV1), s9, s5 (normal + zero damage delta), s12 (rest pos, w=1).
        for v, pos, nrm, uv0 in zip(verts, mesh.positions, mesh.normals, mesh.uv0, strict=True):
            for a in range(3):
                assert abs(v["pos"][a] - pos[a]) <= vm.POSITION_SCALE
                assert abs(v["s12"][a] - pos[a]) <= 2e-3
            assert v["s12"][3] == 1.0
            assert abs(v["sky"] - P.STANDARD_PLATE_SKY) <= 1 / 4096 + 1e-6
            assert abs(v["uv0"][0] - uv0[0]) <= 1e-3 and abs(v["uv0"][1] - uv0[1]) <= 1e-3
            assert abs(v["uv1"][0] - P.PLATE_CLEAN_UV1[0]) <= 1e-3
            assert abs(v["uv1"][1] - P.PLATE_CLEAN_UV1[1]) <= 1e-3
            assert v["s9"] == s9
            assert v["s5"][2:] == (128, 128)
            dec_n = _decode_s5_normal(v["s5"][0], v["s5"][1])
            dot = sum(a * b for a, b in zip(dec_n, nrm, strict=True))
            assert dot > 0.995, (dec_n, nrm, dot)

        # Verify outward CCW winding (front faces +z, rear faces -z).
        out_sign = 1.0 if end == "front" else -1.0
        for t in range(0, len(indices), 3):
            p0, p1, p2 = (np.array(mesh.positions[i]) for i in indices[t : t + 3])
            tri_n = np.cross(p1 - p0, p2 - p0)
            assert tri_n[2] * out_sign > 0.0, (end, tri_n)


def test_synthesize_plate_mesh_custom_crush_and_errors():
    plate = P.Plate("front", (0.0, 0.35), P.STANDARD_PLATE_SIZE["front"], 0.0, -2.0, "flat", "bumperFa")
    # Row-major order [TL, TR, BL, BR] matching PlateMesh.positions (not Plate.corners()).
    base_positions = P.synthesize_plate_mesh(plate).positions
    crushed = [(x, y + 0.05, z - 0.25) for x, y, z in base_positions]
    mesh = P.synthesize_plate_mesh(plate, crush_positions=crushed, sky=0.55)
    verts = _unpack_stride32(mesh.vertices)
    for v, cp in zip(verts, crushed, strict=True):
        expected = (v["pos"][0], v["pos"][1] + 0.05, v["pos"][2] - 0.25)
        for a in range(3):
            assert abs(v["s12"][a] - cp[a]) <= 2e-3
            assert abs(v["s12"][a] - expected[a]) <= 2e-3
        assert v["s12"][3] == 1.0
        assert abs(v["sky"] - 0.55) <= 1 / 4096 + 1e-6

    try:
        P.synthesize_plate_mesh(plate, s9=(0, 0, 1))  # type: ignore[arg-type]
    except ValueError:
        pass
    else:
        raise AssertionError("accepted invalid s9 length")

    try:
        P.synthesize_plate_mesh(plate, crush_positions=crushed[:2])
    except ValueError:
        pass
    else:
        raise AssertionError("accepted mismatched crush_positions length")


def test_host_plates_fallback_standard():
    from unittest import mock

    from dsfforza.convert import damage as damage_mod

    # Minimal synthetic stride-32 VB holding body y in [-0.5, +1.5] and one rear plate quad only.
    u0, v0, u1, v1 = P.PLATE_UV
    body_pts = [(-0.8, -0.5, -2.0), (0.8, -0.5, -2.0), (0.0, 1.5, 2.0)]
    plate_pts = [(0.13, 0.20, -2.0), (-0.13, 0.20, -2.0), (-0.13, 0.08, -2.0), (0.13, 0.08, -2.0)]
    plate_uvs = [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]

    def pack_v(pt, uv):
        return struct.pack(
            "<4h4e4B4B4e",
            int(round(pt[0] * 4096)),
            int(round(pt[1] * 4096)),
            int(round(pt[2] * 4096)),
            2048,
            uv[0],
            uv[1],
            0.98,
            0.01,
            20,
            24,
            0,
            1,
            128,
            128,
            128,
            128,
            pt[0],
            pt[1],
            pt[2],
            1.0,
        )

    elems = [
        vm.VertexElement(0, 4, 1, 0, 0),
        vm.VertexElement(8, 4, 8, 0, 8),
        vm.VertexElement(9, 4, 2, 0, 16),
        vm.VertexElement(5, 4, 6, 0, 20),
        vm.VertexElement(12, 4, 8, 0, 24),
    ]

    def make_mesh(*, include_rear_plate: bool):
        verts = [pack_v(p, (0.1, 0.1)) for p in body_pts]
        idx = [0, 1, 2]
        if include_rear_plate:
            verts.extend(pack_v(p, uv) for p, uv in zip(plate_pts, plate_uvs, strict=True))
            idx.extend([3, 4, 5, 3, 5, 6])
        vb = vm.VertexBuffer(b"\x00" * 8, len(verts), 32, elems, b"".join(verts))
        ib = struct.pack(f"<{len(idx)}H", *idx)
        sub = SimpleNamespace(
            vertex_buffer=0,
            index_buffer=0,
            first_index=0,
            index_count=len(idx),
            base_vertex=0,
            material=P.PLATE_MATERIAL_FULL,
        )
        part0 = SimpleNamespace(lods=[SimpleNamespace(mask=4, submodels=[0])])
        return SimpleNamespace(parts=[part0], submodels=[sub], vertex_buffers=[vb], index_buffers=[ib])

    # 1. Rear-only host: fallback_standard=False keeps rear only; True fills front scaled to body_y (-0.5..1.5).
    with mock.patch.object(damage_mod, "load_mesh", return_value=make_mesh(include_rear_plate=True)):
        hp_legacy = P.host_plates(None, None)
        assert set(hp_legacy.plates) == {"rear"}
        hp_filled = P.host_plates(None, None, fallback_standard=True)
        assert set(hp_filled.plates) == {"front", "rear"}
        assert hp_filled.plates["rear"] == hp_legacy.plates["rear"]
        assert hp_filled.plates["front"].size == P.STANDARD_PLATE_SIZE["front"]
        expected_y = -0.5 + P.STANDARD_PLATE_REL_Y["front"] * 2.0
        assert abs(hp_filled.plates["front"].centre[1] - expected_y) < 1e-4

    # 2. No-plate host: fallback_standard=False stays empty; True fills both ends.
    with mock.patch.object(damage_mod, "load_mesh", return_value=make_mesh(include_rear_plate=False)):
        assert P.host_plates(None, None).plates == {}
        hp_both = P.host_plates(None, None, fallback_standard=True)
        assert set(hp_both.plates) == {"front", "rear"}
        assert hp_both.plates["front"].size == P.STANDARD_PLATE_SIZE["front"]
        assert hp_both.plates["rear"].size == P.STANDARD_PLATE_SIZE["rear"]


def test_cli_plan_host_and_host_free_mutually_exclusive():
    try:
        P.main(["plan", "dummy_car", "--host", "227", "--host-free"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("CLI accepted both --host and --host-free")
