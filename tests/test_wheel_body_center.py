"""Unit tests for the derived DSF wheel-body center rule in patch_hubs / settle_wheels
(research/wheels.md, "Wheel body center"; #936). No game files needed.

    uv run python tests/test_wheel_body_center.py   # or: uv run python -m tests
"""

from __future__ import annotations

import math
import struct

from dsfforza.build import handling
from dsfforza.convert.forza2dsf import entry
from dsfforza.formats import chnk, upvh

_ID_ROT = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)


def _rot_y(deg: float) -> tuple[float, ...]:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return (c, 0.0, -s, 0.0, 0.0, 1.0, 0.0, 0.0, s, 0.0, c, 0.0)


def _make_record(
    *,
    rtype: int,
    role: int = 0,
    flags: int = 0,
    subtree: int = 1,
    hinge: int = -1,
    body: int = -1,
    collision: int = -1,
    wheel: int = -1,
) -> bytes:
    raw = bytearray(upvh.RECORD_SIZE)
    struct.pack_into("<HH", raw, 8, rtype, role)
    struct.pack_into("<I", raw, 0x0C, flags)
    struct.pack_into("<H", raw, 0x14, subtree)
    struct.pack_into("<hhhi", raw, 0x1A, -1, hinge, body, collision)
    struct.pack_into("<bb", raw, 0x26, -1, -1)
    struct.pack_into("<h", raw, 0x2A, -1)
    struct.pack_into("<h", raw, 0x30, -1)
    struct.pack_into("<h", raw, 0x34, -1)
    struct.pack_into("<hhh", raw, 0x3E, -1, -1, wheel)
    return bytes(raw)


def _make_body(rot=_ID_ROT, pos=(0.0, 0.0, 0.0), tail_marker: float = 42.0) -> bytes:
    raw = bytearray(0xB0)
    struct.pack_into("<12f", raw, 0x00, *rot)
    struct.pack_into("<4f", raw, 0x30, *pos, 1.0)
    struct.pack_into("<4f", raw, 0x40, 1.0, 2.0, 3.0, 25.0)  # inertia + mass
    struct.pack_into("<16f", raw, 0x50, *_ID_ROT, 0.0, 0.0, 0.0, 1.0)  # secondary matrix
    struct.pack_into("<4f", raw, 0xA0, tail_marker, 0.0, 0.0, 1.0)
    return bytes(raw)


def _make_pdl_cylinder(
    centre=(0.0, 0.0, 0.0),
    half_w: float = 0.12,
    radius: float = 0.34,
    *,
    prim_type: int = 1,
    ext_z: float = 0.0,
    n_prims: int = 1,
) -> bytes:
    model = bytearray(0x10 + n_prims * 0x60)
    struct.pack_into("<IIfI", model, 0, len(model), n_prims * 0x60, math.sqrt(half_w**2 + 2 * radius**2), n_prims)
    for k in range(n_prims):
        p = 0x10 + k * 0x60
        struct.pack_into("<16f", model, p, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, -1, 0, *centre, 1.0)
        struct.pack_into("<II", model, p + 0x40, 0x60, (0x09 << 8) | (prim_type & 0xFF))
        struct.pack_into("<3f", model, p + 0x50, half_w, radius, ext_z)
    return bytes(model)


def _build_upvh(
    records: list[bytes],
    hinges: list[tuple[float, float, float]],
    bodies: list[bytes],
    hubs: list[tuple[float, float, float]],
    pdl_models: list[bytes],
) -> bytes:
    pdl_body = b"".join(pdl_models)
    pdl = struct.pack("<4I", 1, len(pdl_models), 0x10 + len(pdl_body), 0x10) + pdl_body if pdl_models else b""
    head = bytearray(upvh.HEADER_SIZE)
    head[:4] = b"AWHF"
    struct.pack_into("<6I", head, 4, 0, 0, 26, len(records), 164, len(pdl))
    head[0x2A] = len(hinges)
    head[0x2B] = len(bodies)
    struct.pack_into("<H", head, 0x52, len(hubs))
    hinge_bytes = b"".join(struct.pack("<4f4f2f8x", *p, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0) for p in hinges)
    wheel_bytes = b"".join(struct.pack("<4f4f", *w, 1.0, 0.0, 0.0, 0.0, 1.0) for w in hubs)
    return bytes(head) + b"".join(records) + hinge_bytes + b"".join(bodies) + wheel_bytes + pdl


def _body_mat(raw: bytes, h: upvh.Hierarchy, idx: int):
    off = h.offsets["bodies"] + idx * 0xB0
    m = struct.unpack_from("<16f", raw, off)
    return m[:12], m[12:15], m[15], raw[off + 0x40 : off + 0xB0]


def test_wheel_body_resets_donor_offset_and_rotation():
    """Host 164's 100 mm donor offset and host 124's 4 deg yaw body rotation both map to
    R = I and b = c_pdl - W so spec+0x3800 (-b) and DetachWheel (W R + b = c_pdl) agree."""
    hubs = [(-0.80, -0.35, 1.35), (0.80, -0.35, 1.35), (-0.80, -0.35, -1.35), (0.80, -0.35, -1.35)]
    roles = (28, 27, 30, 29)
    # 0..2: 100.0001 mm donor offset (previously skipped by 100 mm guard); 3: 4 deg yaw rotation
    rot4 = _rot_y(4.0)
    b0 = _make_body(_ID_ROT, (0.9000001, 0.35, -1.35), tail_marker=11.0)
    b1 = _make_body(_ID_ROT, (-0.9000001, 0.35, -1.35), tail_marker=12.0)
    b2 = _make_body(_ID_ROT, (0.9000001, 0.35, 1.35), tail_marker=13.0)
    # Rotated wheel 3: b = -W * R
    wx, wy, wz = hubs[3]
    b3_pos = (-(wx * rot4[0] + wz * rot4[8]), -wy, -(wx * rot4[2] + wz * rot4[10]))
    b3 = _make_body(rot4, b3_pos, tail_marker=14.0)
    # Non-wheel panel body 4 must stay untouched
    b4 = _make_body(_rot_y(12.0), (0.1, -0.2, 0.3), tail_marker=99.0)

    pdl_models = [_make_pdl_cylinder() for _ in range(4)]
    recs = [_make_record(rtype=4, flags=1, subtree=6)]
    for i in range(4):
        recs.append(_make_record(rtype=2, role=roles[i], hinge=i, body=i, collision=i * 0x70, wheel=i))
    recs.append(_make_record(rtype=1, role=5, body=4))

    raw = _build_upvh(recs, hubs, [b0, b1, b2, b3, b4], hubs, pdl_models)
    patched, count = entry.patch_hubs(raw, 1.40, -1.38, 0.77, -0.30, 0.78, -0.31)
    assert count == 4 + 4 + 4  # 4 wheels + 4 hinges + 4 wheel bodies

    h = upvh.parse(patched)
    new_hubs = [w[:3] for w in h.vec4s("wheels")]
    for i, w in enumerate(new_hubs):
        rot, pos, bw, tail = _body_mat(patched, h, i)
        assert rot == _ID_ROT
        assert bw == 1.0
        for a, b in zip(pos, (-w[0], -w[1], -w[2]), strict=True):
            assert abs(a - b) < 1e-6
        assert tail == [b0, b1, b2, b3][i][0x40:]  # inertia, mass, secondary matrix, +0xA0 intact

    # Panel body 4 byte-identical
    off4 = h.offsets["bodies"] + 4 * 0xB0
    assert patched[off4 : off4 + 0xB0] == b4


def test_nonzero_pdl_centre_and_repeat_settle_idempotency():
    """b = c_pdl - W preserves any nonzero PDL cylinder centre across patch_hubs,
    settle_wheels, and repeated identical patch_hubs calls with zero float drift."""
    hubs = [(-0.75, -0.35, 1.30), (0.75, -0.35, 1.30), (-0.75, -0.35, -1.30), (0.75, -0.35, -1.30)]
    centres = [(0.02, -0.01, 0.005), (-0.02, -0.01, 0.005), (0.015, 0.004, -0.008), (-0.015, 0.004, -0.008)]
    pdl_models = [_make_pdl_cylinder(centre=c) for c in centres]
    bodies = [_make_body(_rot_y(3.0), (0.5, 0.5, 0.5)) for _ in range(4)]
    recs = [_make_record(rtype=4, flags=1, subtree=5)] + [
        _make_record(rtype=2, role=28 + i, hinge=i, body=i, collision=i * 0x70, wheel=i) for i in range(4)
    ]
    raw = _build_upvh(recs, hubs, bodies, hubs, pdl_models)

    once, _ = entry.patch_hubs(raw, 1.34, -1.42, 0.79, -0.39, 0.80, -0.40)
    again = once
    for _ in range(16):
        again, _ = entry.patch_hubs(again, 1.34, -1.42, 0.79, -0.39, 0.80, -0.40)
    assert again == once  # exact byte-identical idempotency

    h = upvh.parse(once)
    for i, c in enumerate(centres):
        w = h.vec4s("wheels")[i][:3]
        rot, pos, _, _ = _body_mat(once, h, i)
        assert rot == _ID_ROT
        for j in range(3):
            assert abs((w[j] + pos[j]) - c[j]) < 1e-6  # W * I + b == c_pdl

    # Settle wheels preserves b = c_pdl - W_settled cleanly
    vo3d = handling.VO3D(
        1, {0: 1050.0, 1: 2100.0, 3: 0.29, 4: 0.05, 25: -0.02, 30: -0.37, 32: -0.04, 188: 0.075, 505: 1.13}
    )
    u_leaf = chnk.Entry("UPVH", 0, len(once), 1, 2, None)
    u_leaf.payload = once
    v_leaf = chnk.Entry("VO3D", 0, 0, 1, 2, None)
    v_leaf.payload = vo3d.build()
    full = chnk.Entry(
        "VEHC", 0, 0, 2, 4, None, children=[chnk.Entry("NONR", 0, 0, 2, 4, None, children=[v_leaf, u_leaf])]
    )
    rep = entry.settle_wheels(None, full, log=lambda *_: None)
    assert rep["hubs_patched"] == 12
    hs = upvh.parse(u_leaf.payload)
    for i, c in enumerate(centres):
        w = hs.vec4s("wheels")[i][:3]
        rot, pos, _, _ = _body_mat(u_leaf.payload, hs, i)
        assert rot == _ID_ROT
        for j in range(3):
            assert abs((w[j] + pos[j]) - c[j]) < 1e-6


def test_negative_controls_skip_unbound_disabled_shared_and_non_cylinder():
    """Unbound r.wheel == -1 (hosts 123/131), disabled ancestor (+0x0C == 0), shared r.body,
    duplicate r.wheel, and non-cylinder PDLs (ext_z != 0, prim_type != 1, n_prims != 1) must
    all leave their bodies untouched, while unbound collision == -1 resolves c_pdl = (0, 0, 0)."""
    hubs = [
        (-0.8, -0.3, 1.3),
        (0.8, -0.3, 1.3),
        (-0.8, -0.3, -1.3),
        (0.8, -0.3, -1.3),
        (-0.8, -0.3, -0.2),
        (0.8, -0.3, -0.2),
        (-0.8, -0.3, 0.2),
        (0.8, -0.3, 0.2),
    ]
    sentinel_rot = _rot_y(7.0)
    sentinel_pos = (0.123, -0.456, 0.789)
    # 10 bodies:
    # 0: valid indexed wheel 0 with cylinder PDL (must change)
    # 1: unbound r.wheel == -1 (must stay)
    # 2: wheel 1 under disabled parent (flags == 0) (must stay)
    # 3: shared between wheel 2 and a type-1 part (must stay)
    # 4: wheel 3 with non-cylinder PDL (ext_z != 0) (must stay)
    # 5: wheel 4 with non-cylinder PDL (prim_type != 1, ext_z == 0.0) (must stay)
    # 6: wheel 5 with multi-primitive PDL (n_prims == 2) (must stay)
    # 7, 8: duplicate r.wheel == 6 across two type-2 records (both must stay)
    # 9: valid indexed wheel 7 with unbound collision == -1 (must change with c_pdl = (0, 0, 0))
    bodies = [_make_body(sentinel_rot, sentinel_pos, tail_marker=float(i)) for i in range(10)]
    pdl_models = [
        _make_pdl_cylinder(),  # 0: valid cylinder (offset 0x00, size 0x70)
        _make_pdl_cylinder(ext_z=0.25),  # 1: box/non-cylinder ext_z != 0 (offset 0x70, size 0x70)
        _make_pdl_cylinder(prim_type=2, ext_z=0.0),  # 2: wrong prim_type with ext_z == 0 (offset 0xE0, size 0x70)
        _make_pdl_cylinder(n_prims=2),  # 3: multi-primitive PDL (offset 0x150, size 0xD0)
    ]
    recs = [
        _make_record(rtype=4, flags=1, subtree=13),  # 0: root (covers all 13 records)
        _make_record(rtype=2, role=28, hinge=0, body=0, collision=0x00, wheel=0),  # 1: valid cylinder PDL
        _make_record(rtype=2, role=28, body=1, collision=0x00, wheel=-1),  # 2: unbound r.wheel
        _make_record(rtype=1, role=99, flags=0, subtree=2),  # 3: disabled parent
        _make_record(rtype=2, role=27, hinge=1, body=2, collision=0x00, wheel=1),  # 4: unreachable child
        _make_record(rtype=2, role=30, hinge=2, body=3, collision=0x00, wheel=2),  # 5: shared body 3
        _make_record(rtype=1, role=5, body=3),  # 6: shares body 3
        _make_record(rtype=2, role=29, hinge=3, body=4, collision=0x70, wheel=3),  # 7: ext_z != 0
        _make_record(rtype=2, role=29, hinge=4, body=5, collision=0xE0, wheel=4),  # 8: prim_type != 1
        _make_record(rtype=2, role=29, hinge=5, body=6, collision=0x150, wheel=5),  # 9: n_prims != 1
        _make_record(rtype=2, role=28, hinge=6, body=7, collision=0x00, wheel=6),  # 10: duplicate wheel 6 (a)
        _make_record(rtype=2, role=28, body=8, collision=0x00, wheel=6),  # 11: duplicate wheel 6 (b)
        _make_record(rtype=2, role=27, hinge=7, body=9, collision=-1, wheel=7),  # 12: valid unbound collision == -1
    ]
    assert len(recs) == 13
    raw = _build_upvh(recs, hubs, bodies, hubs, pdl_models)

    patched, count = entry.patch_hubs(raw, 1.5, -1.5, 0.9, -0.2)
    assert count == len(hubs) + len(hubs) + 2  # only bodies 0 and 9 updated
    h = upvh.parse(patched)
    for body_idx, wheel_idx in ((0, 0), (9, 7)):
        rot, pos, _, _ = _body_mat(patched, h, body_idx)
        assert rot == _ID_ROT
        w = h.vec4s("wheels")[wheel_idx][:3]
        for a, b in zip(pos, (-w[0], -w[1], -w[2]), strict=True):
            assert abs(a - b) < 1e-6
    for idx in (1, 2, 3, 4, 5, 6, 7, 8):
        off = h.offsets["bodies"] + idx * 0xB0
        assert patched[off : off + 0xB0] == bodies[idx]


def test_six_wheel_host_updates_all_six_bodies():
    """Six-wheel hosts update all six indexed wheel bodies including the middle axle."""
    hubs = [
        (-0.9, -0.4, 1.8),
        (0.9, -0.4, 1.8),
        (-0.9, -0.4, -0.4),
        (0.9, -0.4, -0.4),
        (-0.9, -0.4, -1.6),
        (0.9, -0.4, -1.6),
    ]
    bodies = [_make_body(_rot_y(2.0), (0.3, 0.3, 0.3)) for _ in range(6)]
    pdl_models = [_make_pdl_cylinder() for _ in range(6)]
    recs = [_make_record(rtype=4, flags=1, subtree=7)] + [
        _make_record(rtype=2, role=28, hinge=i, body=i, collision=i * 0x70, wheel=i) for i in range(6)
    ]
    raw = _build_upvh(recs, hubs, bodies, hubs, pdl_models)
    patched, count = entry.patch_hubs(raw, 1.9, -1.7, 0.95, -0.35, 0.98, -0.38, middle=(0.98, -0.5))
    assert count == 6 + 6 + 6
    h = upvh.parse(patched)
    for i, w in enumerate(h.vec4s("wheels")):
        rot, pos, _, _ = _body_mat(patched, h, i)
        assert rot == _ID_ROT
        for a, b in zip(pos, (-w[0], -w[1], -w[2]), strict=True):
            assert abs(a - b) < 1e-6


if __name__ == "__main__":
    test_wheel_body_resets_donor_offset_and_rotation()
    test_nonzero_pdl_centre_and_repeat_settle_idempotency()
    test_negative_controls_skip_unbound_disabled_shared_and_non_cylinder()
    test_six_wheel_host_updates_all_six_bodies()
    print("OK")
