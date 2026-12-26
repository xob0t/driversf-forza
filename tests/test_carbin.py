"""carbin.parse on synthetic FH1 carbins: an empty first section (FIA_595_68's
roof1) and a skinned section tail (the wheel archives' carbins).

    uv run python tests/test_carbin.py      # or every test: uv run python -m tests
"""

from __future__ import annotations

import math
import random
import struct

from dsfforza.formats import carbin

FLT_MAX = carbin.FLT_MAX


def _u32(*values: int) -> bytes:
    return struct.pack(f">{len(values)}I", *values)


def _vertex(x: int, y: int, z: int) -> bytes:
    # int16 x, y, z, s; u16 uv0, uv1; int16 quaternion (identity); 4 bytes
    return struct.pack(">4h4H4h", x, y, z, 32767, 0, 0, 0, 0, 0, 0, 0, 32767) + b"\0" * 4


def _subsection(name: str, lod: int, indices: list[int]) -> bytes:
    out = b"\0" * 5 + struct.pack(">8f", 0, 1, 0, 1, 0, 1, 0, 1) + b"\0" * 36
    out += struct.pack(">i", len(name)) + name.encode() + struct.pack(">iI", lod, 4)
    out += struct.pack(">14f", *([0.0] * 14)) + _u32(4, 0)
    out += struct.pack(">ii", len(indices), 2) + struct.pack(f">{len(indices)}H", *indices) + b"\0" * 4
    return out


def _section(name: str, lod: int, lod0: int, bounds: tuple, skinned: bool = False) -> bytes:
    """One FH1 (version 3) section with `lod` LOD1 vertices and `lod0` LOD0 vertices."""
    out = _u32(5) + struct.pack(">9f", 0.0, 0.0, 0.0, *bounds)
    out += b"\0" * 28 + _u32(0) + b"\0" * 4 + _u32(0) + b"\0" * 12
    out += bytes([len(name)]) + name.encode() + _u32(3)
    out += _u32(lod, 28 if lod else 0, 1 if skinned else 0) + (_u32(0x1234) if skinned else b"")
    out += b"".join(_vertex(i * 1000, 0, 0) for i in range(lod))
    subs = [_subsection("body", 1, [0, 1, 2])] if lod else []
    out += b"\0" * 4 + _u32(len(subs)) + b"".join(subs) + b"\0" * 4
    out += struct.pack(">iI", lod0, 28 if lod0 else 0)
    if lod0:
        out += _u32(1 if skinned else 0) + (_u32(0x5678) if skinned else b"")
        out += b"".join(_vertex(0, i * 1000, 0) for i in range(lod0))
    if skinned:
        # 3 bytes, 01 01, then u32 3, count, 16, 1, count * 16-byte records per pool
        out += b"\0" * 3 + b"\x01\x01"
        out += _u32(3, lod, 16, 1) + b"\x7f" * (16 * lod) + b"\0" * 4
        out += _u32(3, lod0, 16, 1) + b"\x7f" * (16 * lod0)
    else:
        # main carbin layout: 7 bytes, 01 01, u32 3, count, 4, 1, count * 4 bytes, then
        # an empty LOD0 block; the next section starts 8 bytes after its count
        out += b"\0" * 7 + b"\x01\x01" + _u32(3, lod, 4, 1) + b"\0" * (4 * lod) + _u32(0, 3, 0, 0, 1)
    return out


def _carbin(sections: list[bytes]) -> bytes:
    data = _u32(5) + b"\0" * (0x100 - 4) + _u32(len(sections)) + b"".join(sections)
    return data + _u32(1, 0, 1, 0, 1, 0)  # file footer


BOX = (-1.0, -0.5, -2.0, 1.0, 0.5, 2.0)
EMPTY = (FLT_MAX, FLT_MAX, FLT_MAX, -FLT_MAX, -FLT_MAX, -FLT_MAX)


def test_normal_sections():
    result = carbin.parse_full(_carbin([_section("body", 3, 0, BOX), _section("hooda", 4, 0, BOX)]))
    assert result.complete, (len(result.sections), result.declared)
    assert [s.name for s in result.sections] == ["body", "hooda"]
    assert [len(s.lod_vertices) for s in result.sections] == [3, 4]


def test_triangles_are_kept_per_index_list():
    import dataclasses

    sub = carbin.SubSection("body", 1, 6, (0.0, 1.0) * 4, [0, 1, 2, 3, 0xFFFF, 4, 5, 6])
    first = sub.triangles()
    assert first == [(0, 1, 2), (2, 1, 3), (4, 5, 6)]
    first.append((9, 9, 9))  # the caller's own list
    assert sub.triangles() == [(0, 1, 2), (2, 1, 3), (4, 5, 6)] and sub.triangles() is not sub.triangles()
    sub.index_type = 4
    assert sub.triangles() == [(0, 1, 2), (3, 0xFFFF, 4)]
    sub.indices = [5, 6, 7]
    assert sub.triangles() == [(5, 6, 7)]
    other = dataclasses.replace(sub, indices=[1, 2, 3])
    assert other.triangles() == [(1, 2, 3)] and sub.triangles() == [(5, 6, 7)]
    assert other == dataclasses.replace(other)  # the kept triangles don't count in ==


def test_empty_first_section():
    # FIA_595_68: roof1 has no vertices and the bounds of an empty box. Without
    # accepting those bounds no start position looks like a section.
    data = _carbin([_section("roof1", 0, 0, EMPTY), _section("body", 3, 0, BOX), _section("trunk", 3, 0, BOX)])
    result = carbin.parse_full(data)
    assert result.complete, (len(result.sections), result.declared)
    assert [s.name for s in result.sections] == ["roof1", "body", "trunk"]
    assert result.sections[0].lod_vertices == [] and result.sections[0].subsections == []
    assert len(result.sections[1].lod_vertices) == 3


def test_skinned_tail():
    # A wheel archive's carbin: one section whose LOD and LOD0 pools are skinned
    # (bone flag 1 + an id), with 16-byte per-vertex tail records.
    data = _carbin([_section("wheel", 5, 6, BOX, skinned=True)])
    result = carbin.parse_full(data)
    assert result.complete, (len(result.sections), result.declared)
    (wheel,) = result.sections
    assert wheel.name == "wheel" and len(wheel.lod_vertices) == 5 and len(wheel.lod0_vertices) == 6
    assert result.end == len(data) - 24  # stops at the footer


def test_skinned_tail_between_sections():
    data = _carbin([_section("wheel", 5, 6, BOX, skinned=True), _section("body", 3, 0, BOX)])
    result = carbin.parse_full(data)
    assert [s.name for s in result.sections] == ["wheel", "body"]


def _load(main: list[bytes], wheel_archive: list[bytes] | None = None):
    import tempfile
    from pathlib import Path

    from dsfforza.convert import forza2dsf

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "CAR_Test_10.carbin").write_bytes(_carbin(main))
        if wheel_archive is not None:
            (folder / forza2dsf.WHEEL_CARBIN).write_bytes(_carbin(wheel_archive))
        return forza2dsf.load_car(folder, "CAR_Test_10")


def test_load_car_wheel_section():
    car = _load([_section("body", 3, 0, BOX), _section("wheel", 4, 0, BOX)], [_section("wheel", 5, 6, BOX, True)])
    assert [s.name for s in car.wheel] == ["wheel"] and len(car.wheel[0].lod_vertices) == 4  # the main carbin's
    assert [s.name for s in car.body] == ["body"]


def test_load_car_wheel_variants():
    # AUS_MiniCooperS_65: wheela (vanilla) and wheelb (upgrade), no wheel
    car = _load([_section("body", 3, 0, BOX), _section("wheela", 4, 0, BOX), _section("wheelb", 5, 0, BOX)])
    assert [s.name for s in car.wheel] == ["wheela"]
    assert [s.name for s in car.body] == ["body"]  # neither variant is drawn as body


def test_load_car_wheel_archive():
    # FER_360_99, LAM_Gallardo_05...: no wheel in the main carbin, only in the wheel archive's
    car = _load([_section("body", 3, 0, BOX)], [_section("wheel", 5, 6, BOX, True)])
    assert [s.name for s in car.wheel] == ["wheel"] and len(car.wheel[0].lod_vertices) == 5
    assert [s.name for s in car.body] == ["body"]


def test_load_car_no_wheel():
    try:
        _load([_section("body", 3, 0, BOX)])
    except ValueError as error:
        assert "no wheel section" in str(error)
    else:
        raise AssertionError("a car without any wheel must fail")


# --- carbin._decode_pool ----------------------------------------------------------------


def _decode_pool_reference(raw: bytes, count: int, size: int, section: carbin.Section) -> list:
    """The original per-vertex loop."""
    import struct

    def shortn(v):
        return v / 32767.0

    def quat_row0(x, y, z, w):
        if w < 0:
            x, y, z, w = -x, -y, -z, -w
        n = (1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y))
        length = math.sqrt(sum(c * c for c in n)) or 1.0
        return (n[0] / length, n[1] / length, n[2] / length)

    if count == 0:
        return []
    spos, rest = [], []
    for i in range(count):
        base = i * size
        x, y, z, s, u0, v0, u1, v1, qx, qy, qz, qw = struct.unpack_from(">4h4H4h", raw, base)
        scale = shortn(s)
        spos.append((shortn(x) * scale, shortn(y) * scale, shortn(z) * scale))
        rest.append(
            (
                (u0 / 65535, v0 / 65535),
                (u1 / 65535, v1 / 65535),
                quat_row0(shortn(qx), shortn(qy), shortn(qz), shortn(qw)),
                raw[base + 24 : base + size],
            )
        )
    lo = [min(p[a] for p in spos) for a in range(3)]
    hi = [max(p[a] for p in spos) for a in range(3)]
    vertices = []
    for p, (uv0, uv1, normal, extra) in zip(spos, rest):
        world = []
        for a in range(3):
            span = hi[a] - lo[a]
            t = (p[a] - lo[a]) / span if abs(span) > 1e-12 else 0.0
            world.append(
                section.target_min[a] + t * (section.target_max[a] - section.target_min[a]) + section.offset[a]
            )
        vertices.append(carbin.Vertex(tuple(world), uv0, uv1, normal, extra))
    return vertices


def _bits(vertices: list) -> list:
    """Every float as its bit pattern (0.0 and -0.0 differ), and the extra bytes."""
    import struct

    out = []
    for v in vertices:
        floats = (*v.position, *v.uv0, *v.uv1, *v.normal)
        assert all(type(f) is float for f in floats)
        out.append((struct.pack(f"<{len(floats)}d", *floats), v.extra))
    return out


def test_decode_pool_matches_the_vertex_loop():
    import struct

    rng = random.Random(5)
    picks = (0, 1, -1, 32767, -32767, -32768, 16384, -16384)

    def short(spread: int) -> int:
        return rng.choice(picks) if rng.random() < 0.3 else rng.randint(-spread, spread)

    for trial in range(60):
        size = rng.choice(carbin.VERTEX_SIZES)
        count = rng.choice((1, 2, 3, 17, 400))
        flat = rng.random() < 0.2  # an axis with a single value (span 0)
        raw = b""
        for _ in range(count):
            x, y, z = (0 if flat and a == 1 else short(rng.choice((3, 32768))) for a in range(3))
            s = rng.choice((32767, -32767, 0, 1, rng.randint(-32768, 32767)))
            uv = [rng.choice((0, 65535, rng.randint(0, 65535))) for _ in range(4)]
            quat = [short(32768) for _ in range(4)]
            if rng.random() < 0.1:
                quat = [0, 0, 0, 0]
            raw += struct.pack(">4h4H4h", x, y, z, s, *uv, *quat) + rng.randbytes(size - 24)
        bounds = [rng.uniform(-3, 3) for _ in range(6)] if trial % 5 else [0.0, -0.0, 1.0, -0.0, 0.0, 2.0]
        section = carbin.Section(
            "body", tuple(rng.uniform(-1, 1) for _ in range(3)), tuple(bounds[:3]), tuple(bounds[3:])
        )
        assert _bits(carbin._decode_pool(raw, count, size, section)) == _bits(
            _decode_pool_reference(raw, count, size, section)
        ), trial


# --- carbin._VertexPool pickling --------------------------------------------------------


def _sample_lazy_pool(position_step: tuple[float, float, float] | None = (1e-4, 2e-4, 3e-4)):
    import numpy as np

    pos = np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0], [7.0, 8.0, 9.0]], dtype=np.float64)
    nrm = np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]], dtype=np.float64)
    uv0 = np.array([[0.1, 0.2], [0.3, 0.4], [0.5, 0.6]], dtype=np.float64)
    uv1 = np.array([[0.6, 0.5], [0.4, 0.3], [0.2, 0.1]], dtype=np.float64)
    extra = np.array([[10, 20, 30, 40], [50, 60, 70, 80], [90, 100, 110, 120]], dtype=np.uint8)
    ao = np.ascontiguousarray(extra[:, 0])
    quats = np.array([[0, 0, 0, 32767], [0, 0, 0, 32767], [0, 0, 0, 32767]], dtype=np.int16)
    return carbin._VertexPool(
        None,
        (pos, nrm, uv0, uv1, ao),
        extra_arr=extra,
        position_step=position_step,
        quaternions=quats,
    )


def test_vertex_pool_pickle_roundtrip_lazy():
    import pickle

    for step in (None, (1e-4, 2e-4, 3e-4)):
        pool = _sample_lazy_pool(position_step=step)
        assert pool[0].position == (1.0, 2.0, 3.0)
        assert pool._items is None and pool._reads == 1

        restored = pickle.loads(pickle.dumps(pool))
        for slot in carbin._VertexPool.__slots__:
            getattr(restored, slot)
        assert restored._items is None
        assert restored._reads == 0
        assert restored.position_step == step
        assert len(restored) == 3 and bool(restored)

        v0 = restored[0]
        assert v0 == carbin.Vertex((1.0, 2.0, 3.0), (0.1, 0.2), (0.6, 0.5), (0.0, 1.0, 0.0), bytes([10, 20, 30, 40]))
        assert restored._reads == 1
        assert restored._items is None

        v_last = restored[-1]
        assert v_last.position == (7.0, 8.0, 9.0)
        assert restored._reads == 2

        sliced = restored[0:2]
        assert [v.position for v in sliced] == [(1.0, 2.0, 3.0), (4.0, 5.0, 6.0)]
        assert restored.position_step == step
        assert restored == pool

    # End-to-end parsed Section round-trip (matches cached carbin pickles).
    result = carbin.parse_full(_carbin([_section("body", 4, 0, BOX)]))
    section = result.sections[0]
    assert isinstance(section.lod_vertices, carbin._VertexPool)
    assert section.lod_vertices._items is None
    expected_step = section.lod_vertices.position_step
    assert expected_step is not None
    restored_section = pickle.loads(pickle.dumps(section))
    verts = restored_section.lod_vertices
    assert verts._items is None and verts._reads == 0
    assert verts.position_step == expected_step
    assert len(verts) == 4
    assert verts[0] == section.lod_vertices[0]
    assert verts._reads == 1


def test_vertex_pool_unpickle_legacy_state_tuples():
    pool = _sample_lazy_pool(position_step=(1e-4, 2e-4, 3e-4))
    items, arrays, extra_arr, n, quats, _step = pool.__getstate__()

    # Legacy 5-tuple from cached pickles created before _position_step was serialized.
    legacy5 = carbin._VertexPool.__new__(carbin._VertexPool)
    legacy5.__setstate__((items, arrays, extra_arr, n, quats))
    for slot in carbin._VertexPool.__slots__:
        getattr(legacy5, slot)
    assert legacy5._items is None
    assert legacy5._reads == 0
    assert legacy5.position_step is None
    assert legacy5.quaternions is quats
    assert len(legacy5) == 3
    assert legacy5[0].position == (1.0, 2.0, 3.0)
    assert legacy5._reads == 1
    assert [v.position for v in legacy5[1:3]] == [(4.0, 5.0, 6.0), (7.0, 8.0, 9.0)]

    # Legacy 4-tuple (before quaternions and _position_step) and dict/fallback states.
    for state in (
        (items, arrays, extra_arr, n),
        {"_arrays": arrays, "_extra_arr": extra_arr},
        None,
    ):
        legacy = carbin._VertexPool.__new__(carbin._VertexPool)
        legacy.__setstate__(state)
        for slot in carbin._VertexPool.__slots__:
            getattr(legacy, slot)
        assert legacy._reads == 0
        assert legacy.position_step is None
        assert legacy.quaternions is None
        if isinstance(state, tuple):
            assert legacy._items is None and len(legacy) == 3
            assert legacy[0].position == (1.0, 2.0, 3.0)
            assert legacy._reads == 1


def test_read_header_wheel_axis_fm4_and_fh1():
    for version, o_ax in ((2, 0x238), (3, 0x23C)):
        buf = bytearray(0x260)
        struct.pack_into(">4f", buf, o_ax, 0.0, 0.277227, 0.960804, 0.0)
        ax = carbin.read_header_wheel_axis(bytes(buf), version)
        assert ax is not None
        assert abs(math.sqrt(sum(c * c for c in ax)) - 1.0) < 1e-12
        assert math.dist(ax, (0.0, 0.277227, 0.960804)) < 1e-5

        # Slightly unnormalized (~1.01) is accepted and normalized to unit length.
        buf_s = bytearray(0x260)
        struct.pack_into(">4f", buf_s, o_ax, 0.0, 0.277227 * 1.02, 0.960804 * 1.02, 0.0)
        ax_s = carbin.read_header_wheel_axis(bytes(buf_s), version)
        assert ax_s is not None and abs(math.sqrt(sum(c * c for c in ax_s)) - 1.0) < 1e-12

        # Reject zero vector, non-unit length, non-zero w, NaN/Inf, wrong version, short header.
        for bad in (
            (0.0, 0.0, 0.0, 0.0),
            (0.0, 0.3, 0.4, 0.0),
            (0.0, 1.0, 1.0, 0.0),
            (0.0, 0.0, 1.0, 1.0),
            (float("nan"), 0.0, 1.0, 0.0),
            (0.0, float("inf"), 1.0, 0.0),
        ):
            b = bytearray(0x260)
            struct.pack_into(">4f", b, o_ax, *bad)
            assert carbin.read_header_wheel_axis(bytes(b), version) is None, bad

        assert carbin.read_header_wheel_axis(bytes(buf), version, header_end=o_ax + 12) is None
        assert carbin.read_header_wheel_axis(bytes(buf), 1) is None

    def _section_v2(name: str, bounds: tuple) -> bytes:
        """Minimal FM4 (section version 2) section with 0 vertices."""
        out = _u32(5) + struct.pack(">9f", 0.0, 0.0, 0.0, *bounds)
        out += b"\0" * 28 + _u32(0) + b"\0" * 4 + _u32(0) + b"\0" * 12
        out += bytes([len(name)]) + name.encode() + _u32(2)
        out += _u32(0, 0) + b"\0" * 4 + _u32(0) + b"\0" * 4 + struct.pack(">iI", 0, 0)
        return out + b"\0" * 9 + _u32(0, 0) + b"\0" * 4 + _u32(0, 0)

    def _make_sec(name: str, ver: int) -> bytes:
        return _section_v2(name, BOX) if ver == 2 else _section(name, 3, 0, BOX)

    # parse_full populates steering_wheel_position and steering_wheel_axis from a >=0x260 header
    # for cockpit-capable TypeIds (2 FM4, 5 FH1) when both fields are valid.
    for type_id, ver, o_pos, o_ax in ((2, 2, 0x228, 0x238), (5, 3, 0x22C, 0x23C)):
        hdr = bytearray(0x260)
        struct.pack_into(">I", hdr, 0, type_id)
        struct.pack_into(">4f", hdr, o_pos, 0.2496, 0.7465, -0.1853, 0.0)
        struct.pack_into(">4f", hdr, o_ax, 0.0, 0.277227, 0.960804, 0.0)
        data = bytes(hdr) + _u32(1) + _make_sec("steering_wheel", ver) + _u32(1, 0, 1, 0, 1, 0)
        res = carbin.parse_full(data)
        assert res.complete
        assert res.steering_wheel_position is not None
        assert math.dist(res.steering_wheel_position, (0.2496, 0.7465, -0.1853)) < 1e-4
        assert res.steering_wheel_axis is not None
        assert math.dist(res.steering_wheel_axis, (0.0, 0.277227, 0.960804)) < 1e-5

    # TypeId 1 (caliper/rotor) and TypeId 3 (wheel) must never leak wheel header fields.
    for bad_type, ver, o_pos, o_ax in ((1, 2, 0x228, 0x238), (1, 3, 0x22C, 0x23C), (3, 2, 0x228, 0x238)):
        hdr = bytearray(0x260)
        struct.pack_into(">I", hdr, 0, bad_type)
        struct.pack_into(">4f", hdr, o_pos, 0.2496, 0.7465, -0.1853, 0.0)
        struct.pack_into(">4f", hdr, o_ax, 0.0, 0.277227, 0.960804, 0.0)
        data = bytes(hdr) + _u32(1) + _make_sec("caliperLF", ver) + _u32(1, 0, 1, 0, 1, 0)
        res = carbin.parse_full(data)
        assert res.complete
        assert res.steering_wheel_position is None and res.steering_wheel_axis is None

    # Stub cockpit headers (zero pos + default unit axis) and half-populated headers return (None, None).
    for o_pos_val, o_ax_val in (
        ((0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0)),
        ((0.0, 0.0, 0.0, 0.0), (-1.0, 0.0, 0.0, 0.0)),
        ((0.2496, 0.7465, -0.1853, 0.0), (0.0, 0.0, 0.0, 0.0)),
    ):
        hdr = bytearray(0x260)
        struct.pack_into(">I", hdr, 0, 5)
        struct.pack_into(">4f", hdr, 0x22C, *o_pos_val)
        struct.pack_into(">4f", hdr, 0x23C, *o_ax_val)
        data = bytes(hdr) + _u32(1) + _section("steering_wheel", 3, 0, BOX) + _u32(1, 0, 1, 0, 1, 0)
        res = carbin.parse_full(data)
        assert res.complete
        assert res.steering_wheel_position is None and res.steering_wheel_axis is None

    # Short header (start < 0x248) returns (None, None).
    short_hdr = bytearray(0x200)
    struct.pack_into(">I", short_hdr, 0, 2)
    short_data = bytes(short_hdr) + _u32(1) + _section_v2("body", BOX) + _u32(1, 0, 1, 0, 1, 0)
    res_short = carbin.parse_full(short_data)
    assert res_short.complete
    assert res_short.steering_wheel_position is None and res_short.steering_wheel_axis is None
