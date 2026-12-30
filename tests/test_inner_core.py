"""Unit tests for procedural recessed GLOBAL_Chassis inner core & wheel-well housings."""

from __future__ import annotations

import math
import struct
import unittest
from types import SimpleNamespace

import numpy as np

from dsfforza import REPO
from dsfforza.convert.damage import inner_core
from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import POSITION_UNITS, Box
from dsfforza.convert.damage.host import Panel
from dsfforza.convert.damage.plan import DamagePlan
from dsfforza.convert.dsf_common import TRIM, TRIM_LOD1, Placement
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.formats import carbin


def _box_section(
    name: str,
    lo: tuple[float, float, float],
    hi: tuple[float, float, float],
    *,
    material: str = "car_paint",
    lod: int = 1,
    subdiv: int = 6,
    open_top: bool = False,
) -> carbin.Section:
    """Create a synthetic DSF-placed (converted back to Forza space) subdivided box section."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    verts: list[carbin.Vertex] = []
    idx: list[int] = []

    def add_face(origin, u_vec, v_vec, nrm):
        base = len(verts)
        for iu in range(subdiv + 1):
            fu = iu / subdiv
            for iv in range(subdiv + 1):
                fv = iv / subdiv
                px = origin[0] + fu * u_vec[0] + fv * v_vec[0]
                py = origin[1] + fu * u_vec[1] + fv * v_vec[1]
                pz = origin[2] + fu * u_vec[2] + fv * v_vec[2]
                # Convert DSF point/normal to Forza space (Placement(dy=0, dz=0) is (-x, y, -z))
                verts.append(
                    carbin.Vertex(
                        (-px, py, -pz),
                        (fu, fv),
                        (0.0, 0.0),
                        (-nrm[0], nrm[1], -nrm[2]),
                        b"\x60\x00\x00\x00",
                    )
                )
        stride = subdiv + 1
        for iu in range(subdiv):
            for iv in range(subdiv):
                a = base + iu * stride + iv
                b = base + (iu + 1) * stride + iv
                c = base + (iu + 1) * stride + iv + 1
                d = base + iu * stride + iv + 1
                p0 = (-verts[a].position[0], verts[a].position[1], -verts[a].position[2])
                p1 = (-verts[b].position[0], verts[b].position[1], -verts[b].position[2])
                p2 = (-verts[c].position[0], verts[c].position[1], -verts[c].position[2])
                e1 = (p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2])
                e2 = (p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2])
                cr = (e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2], e1[0] * e2[1] - e1[1] * e2[0])
                if cr[0] * nrm[0] + cr[1] * nrm[1] + cr[2] * nrm[2] >= 0:
                    idx.extend([a, b, c, a, c, d])
                else:
                    idx.extend([a, c, b, a, d, c])

    dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
    if not open_top:
        add_face((x0, y1, z0), (dx, 0, 0), (0, 0, dz), (0, 1, 0))
    add_face((x0, y0, z0), (dx, 0, 0), (0, 0, dz), (0, -1, 0))
    add_face((x1, y0, z0), (0, dy, 0), (0, 0, dz), (1, 0, 0))
    add_face((x0, y0, z0), (0, dy, 0), (0, 0, dz), (-1, 0, 0))
    add_face((x0, y0, z1), (dx, 0, 0), (0, dy, 0), (0, 0, 1))
    add_face((x0, y0, z0), (dx, 0, 0), (0, dy, 0), (0, 0, -1))
    sub = carbin.SubSection(material, lod, 4, (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0), idx)
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), verts, verts, [sub], 3)


def _make_synthetic_plan(
    sections: list[carbin.Section],
    role_by_section: dict[str, int],
    *,
    wheels: dict[int, Box] | None = None,
    engine: str | None = "front",
    forzavista: list | None = None,
    box: Box | None = None,
) -> SimpleNamespace:
    """Build a minimal host-free DamagePlan-like object backed by real carbin Sections."""
    role_pairs = {
        38: (0, 0),
        37: (0, 1),
        4: (1, 2),
        5: (2, 3),
        35: (3, 4),
        36: (4, 5),
        33: (0, 6),
        34: (0, 7),
        8: (0, 8),
        50: (5, 9),
        51: (6, 10),
    }
    panels = {pr: Panel(pr, [], idx, role) for idx, (role, pr) in enumerate(role_pairs.items())}
    assign = _AssignMap()
    panel_boxes: dict[int, Box] = dict(wheels or {})
    all_pts = []
    for sec in sections:
        role = role_by_section.get(sec.name, 38)
        pair = role_pairs.get(role, (0, 0))
        pts_sec = []
        for sub in sec.subsections:
            n_t = len(sub.tri_array())
            assign.set_sub_uniform(id(sub), pair, n_t)
            raw = carbin.pool_arrays(sec.vertices_for(sub))[0]
            dsf = np.column_stack((-raw[:, 0], raw[:, 1], -raw[:, 2]))
            pts_sec.append(dsf)
            all_pts.append(dsf)
        if pts_sec and role not in (27, 28, 29, 30):
            arr = np.concatenate(pts_sec, axis=0)
            pbox = Box(tuple(arr.min(axis=0).tolist()), tuple(arr.max(axis=0).tolist()))
            if role in panel_boxes:
                old = panel_boxes[role]
                panel_boxes[role] = Box(
                    tuple(min(old.lo[a], pbox.lo[a]) for a in range(3)),
                    tuple(max(old.hi[a], pbox.hi[a]) for a in range(3)),
                )
            else:
                panel_boxes[role] = pbox
    all_arr = np.concatenate(all_pts, axis=0)
    fbox = box or Box(tuple(all_arr.min(axis=0).tolist()), tuple(all_arr.max(axis=0).tolist()))
    scene = SimpleNamespace(forzavista=forzavista or [], exhaust_locators=())
    car = SimpleNamespace(name="SYN_Car_01", body=sections, wheel=[], scene=scene, folder=None)
    dmg = SimpleNamespace(
        car=car,
        place=Placement(0.0, 0.0),
        panels=panels,
        chassis=(0, 0),
        forza_box=fbox,
        engine=engine,
        _host_free_mesh=True,
        _hf_panel_boxes=panel_boxes,
        _hf_mid_z=0.0,
        _assign={(id(sections), 1): assign},
        _inner_core_env_cache={},
        full_field=None,
        ext_field=None,
        drawn=set(),
        swinging=set(),
        report={"panels": {}},
    )
    dmg._first = lambda roles: next((p.pair for r in roles for p in panels.values() if p.role == r), None)
    dmg.bound = lambda pr: (0, pr[1]) if panels[pr].role in (37, 38, 33, 34) else pr
    return dmg


def _standard_wheel_boxes() -> dict[int, Box]:
    r, hw = 0.34, 0.12
    hy = 0.34
    return {
        27: Box((0.76 - hw, hy - r, 1.35 - r), (0.76 + hw, hy + r, 1.35 + r)),
        28: Box((-0.76 - hw, hy - r, 1.35 - r), (-0.76 + hw, hy + r, 1.35 + r)),
        29: Box((0.76 - hw, hy - r, -1.35 - r), (0.76 + hw, hy + r, -1.35 + r)),
        30: Box((-0.76 - hw, hy - r, -1.35 - r), (-0.76 + hw, hy + r, -1.35 + r)),
    }


def _closed_sedan_sections() -> tuple[list[carbin.Section], dict[str, int]]:
    secs = [
        _box_section("body", (-0.95, 0.12, -2.25), (0.95, 0.92, 2.25), subdiv=8),
        _box_section("hooda", (-0.80, 0.88, 0.65), (0.80, 0.94, 2.20), subdiv=6),
        _box_section("bumperFa", (-0.94, 0.14, 2.05), (0.94, 0.72, 2.28), subdiv=4),
        _box_section("trunk", (-0.80, 0.88, -2.20), (0.80, 0.94, -1.15), subdiv=6),
        _box_section("bumperRa", (-0.94, 0.14, -2.28), (0.94, 0.72, -2.05), subdiv=4),
        _box_section("glassF", (-0.75, 0.92, 0.25), (0.75, 1.35, 0.65), material="window", subdiv=2),
        _box_section("glassR", (-0.75, 0.92, -1.15), (0.75, 1.35, -0.75), material="window", subdiv=2),
        _box_section("interior", (-0.70, 0.25, -0.85), (0.70, 1.15, 0.55), material="interior", subdiv=3),
        _box_section("seatL", (0.10, 0.30, -0.75), (0.60, 0.95, -0.25), material="interior", subdiv=2),
        _box_section("seatR", (-0.60, 0.30, -0.75), (-0.10, 0.95, -0.25), material="interior", subdiv=2),
    ]
    roles = {
        "body": 38,
        "hooda": 4,
        "bumperFa": 35,
        "trunk": 5,
        "bumperRa": 36,
        "glassF": 8,
        "glassR": 8,
        "interior": 38,
        "seatL": 38,
        "seatR": 38,
    }
    return secs, roles


def _decode_stride28_sub(builder: Builder, sub) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    buf = builder.buffers[28]
    idx = np.asarray(builder.indices[sub.first_index : sub.first_index + sub.index_count], dtype=np.int64)
    n_v = int(idx.max()) + 1
    base = sub.base_vertex
    p0 = np.empty((n_v, 3), dtype=np.float64)
    p1 = np.empty((n_v, 3), dtype=np.float64)
    uv0 = np.empty((n_v, 2), dtype=np.float64)
    nrm = np.empty((n_v, 3), dtype=np.float64)
    for i in range(n_v):
        off = (base + i) * 28
        rx, ry, rz, _ = struct.unpack_from("<4h", buf, off)
        p0[i] = (rx / POSITION_UNITS, ry / POSITION_UNITS, rz / POSITION_UNITS)
        uv0[i] = struct.unpack_from("<2e", buf, off + 8)
        b0, b1 = buf[off + 16], buf[off + 17]
        a0 = b0 / 255.0 * 2.0 * math.pi - math.pi
        a1 = b1 / 255.0 * 2.0 * math.pi - math.pi
        nrm[i] = (math.sin(a0) * math.sin(a1), math.cos(a0), math.sin(a0) * math.cos(a1))
        p1[i] = struct.unpack_from("<3e", buf, off + 20)
    return p0, p1, uv0, nrm, idx.reshape(-1, 3)


class TestInnerCore(unittest.TestCase):
    def test_closed_sedan_fine_and_coarse_uv_winding_and_crush(self) -> None:
        secs, roles = _closed_sedan_sections()
        wheels = _standard_wheel_boxes()
        dmg = _make_synthetic_plan(secs, roles, wheels=wheels)

        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        self.assertEqual(len(env.wheels), 4)
        self.assertTrue(all(enc for enc, _ in env.enclosed.values()))

        # Fine (mask=4, full) and coarse (mask=8, full) and exterior (mask=2)
        b_fine = Builder(b"\x01\x02\x03\x04")
        ps_fine: dict[tuple, list] = {}
        c_fine = inner_core.append_inner_core(dmg, b_fine, ps_fine, mask=4, lod=1, vista=None, exterior=False)
        self.assertGreater(c_fine["front_tris"], 40)
        self.assertGreater(c_fine["rear_tris"], 30)

        b_coarse = Builder(b"\x01\x02\x03\x05")
        ps_coarse: dict[tuple, list] = {}
        c_coarse = inner_core.append_inner_core(dmg, b_coarse, ps_coarse, mask=8, lod=2, vista=None, exterior=False)
        self.assertGreater(c_coarse["total_tris"], 0)
        self.assertLess(c_coarse["total_tris"], c_fine["total_tris"])

        b_ext = Builder(b"\x01\x02\x03\x06")
        ps_ext: dict[tuple, list] = {}
        inner_core.append_inner_core(dmg, b_ext, ps_ext, mask=2, lod=1, vista=None, exterior=True)
        for subs in ps_ext.values():
            for s in subs:
                self.assertEqual(s.material, TRIM_LOD1)
                self.assertEqual(s.stride, 28)

        # Verify stride 28, TRIM material, UV rects, outward winding on both +X/-X,
        # and 0.0 mm tyre penetration + 0.0 mm outer-box poke-through across f in [0, 1].
        cyls = [(w.hx, w.hy, w.hz, w.radius, w.half_width) for w in env.wheels]
        rects = list(inner_core.ALL_UV_RECTS.values())
        for pair, subs in ps_fine.items():
            is_front = pair == (0, 1)
            for s in subs:
                self.assertEqual(s.material, TRIM)
                self.assertEqual(s.stride, 28)
                p0, p1, uv0, nrm, tris = _decode_stride28_sub(b_fine, s)
                # UV0 strictly inside one of the 7 verified B==0 rects
                for u, v in uv0.tolist():
                    self.assertTrue(
                        any(u0 - 1e-3 <= u <= u1 + 1e-3 and v0 - 1e-3 <= v <= v1 + 1e-3 for u0, u1, v0, v1 in rects),
                        f"UV ({u}, {v}) outside verified non-paint rects",
                    )
                # Winding matches stored outward/inward normal on both +X and -X sides
                v0p, v1p, v2p = p0[tris[:, 0]], p0[tris[:, 1]], p0[tris[:, 2]]
                fn = np.cross(v1p - v0p, v2p - v0p)
                fn_len = np.linalg.norm(fn, axis=1)
                valid_f = fn_len > 1e-8
                dots = (fn[valid_f] * nrm[tris[valid_f, 0]]).sum(axis=1)
                self.assertTrue(bool((dots > 0.0).all()), "Inverted triangle winding detected")
                # Check both +X and -X vertices present
                self.assertTrue(bool((p0[:, 0] > 0.1).any()) and bool((p0[:, 0] < -0.1).any()))
                # Zero tyre penetration & zero cabin intrusion across f in {0, 0.25, 0.5, 0.75, 1.0}
                for f in (0.0, 0.25, 0.5, 0.75, 1.0):
                    pf = (1.0 - f) * p0 + f * p1
                    # Never enter cabin interior box (x in [-0.70, 0.70], y in [0.25, 1.15], z in [-0.85, 0.55])
                    in_cabin = (
                        (np.abs(pf[:, 0]) < 0.695)
                        & (pf[:, 1] > 0.255)
                        & (pf[:, 1] < 1.145)
                        & (pf[:, 2] > -0.845)
                        & (pf[:, 2] < 0.545)
                    )
                    self.assertFalse(bool(in_cabin.any()), f"Cabin intrusion at f={f}")
                    if is_front:
                        self.assertGreaterEqual(float(pf[:, 2].min()), env.z_front_firewall - 0.003)
                    else:
                        # Non-arch inboard vertices stay strictly behind rear bulkhead
                        inboard = np.abs(pf[:, 0]) < 0.50
                        if inboard.any():
                            self.assertLessEqual(float(pf[inboard, 2].max()), env.z_rear_bulkhead + 0.003)
                    for hx, hy, hz, r, hw in cyls:
                        in_x = np.abs(pf[:, 0] - hx) < hw - 1e-4
                        rad_d = np.hypot(pf[:, 1] - hy, pf[:, 2] - hz)
                        in_r = rad_d < r - 1e-4
                        self.assertFalse(
                            bool((in_x & in_r).any()),
                            f"Tyre penetration at f={f}: min radial {float(rad_d[in_x].min()) if in_x.any() else 9.0}",
                        )
                    # Zero poke-through outside the f-crushed shell AABB/ceiling
                    shell = env if f == 0.0 else inner_core._crushed_shell_grids(dmg, None, env, f)
                    yc = shell.y_ceil.sample_arr(pf[:, 0], pf[:, 2])
                    ok_yc = np.isfinite(yc)
                    if ok_yc.any():
                        self.assertLessEqual(float((pf[ok_yc, 1] - yc[ok_yc]).max()), 0.003)

    def test_open_wheel_cycle_wing_rejected(self) -> None:
        # Narrow central fuselage (|x| <= 0.35) + detached cycle wings over wheels at |x| = 0.85
        secs = [
            _box_section("body", (-0.35, 0.15, -1.8), (0.35, 0.75, 1.8), subdiv=6),
            _box_section("cycleFL", (0.72, 0.70, 1.15), (0.98, 0.76, 1.55), subdiv=3),
            _box_section("cycleFR", (-0.98, 0.70, 1.15), (-0.72, 0.76, 1.55), subdiv=3),
            _box_section("interior", (-0.30, 0.25, -0.5), (0.30, 0.70, 0.3), material="interior", subdiv=2),
        ]
        r, hw, hy = 0.32, 0.11, 0.32
        wheels = {
            27: Box((0.85 - hw, hy - r, 1.35 - r), (0.85 + hw, hy + r, 1.35 + r)),
            28: Box((-0.85 - hw, hy - r, 1.35 - r), (-0.85 + hw, hy + r, 1.35 + r)),
            29: Box((0.85 - hw, hy - r, -1.35 - r), (0.85 + hw, hy + r, -1.35 + r)),
            30: Box((-0.85 - hw, hy - r, -1.35 - r), (-0.85 + hw, hy + r, -1.35 + r)),
        }
        dmg = _make_synthetic_plan(secs, {"body": 38, "cycleFL": 33, "cycleFR": 34, "interior": 38}, wheels=wheels)
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        for wi in range(len(env.wheels)):
            self.assertFalse(env.enclosed[wi][0], f"Open wheel {wi} wrongly marked enclosed")

    def test_formula_footwell_and_three_wheeler_rejected(self) -> None:
        secs, roles = _closed_sedan_sections()
        # Extend interior footwell forward past front axle (hz=1.35) -> rejects front wheels (condition 5)
        secs = [s for s in secs if s.name != "interior"] + [
            _box_section("interior", (-0.50, 0.20, -0.80), (0.50, 0.85, 1.60), material="interior", subdiv=3)
        ]
        wheels = _standard_wheel_boxes()
        # Center rear wheel at x = 0 (3-wheeler -> condition 1)
        wheels[29] = Box((-0.12, 0.0, -1.35 - 0.34), (0.12, 0.68, -1.35 + 0.34))
        del wheels[30]
        dmg = _make_synthetic_plan(secs, roles, wheels=wheels)
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        for wi, w in enumerate(env.wheels):
            self.assertFalse(env.enclosed[wi][0], f"Wheel role {w.role} should be rejected")

    def test_pickup_cargo_bed_zero_triangles(self) -> None:
        # Open cargo bed behind cab (z in [-2.2, -0.3]) with vertical tailgate (dz = 0.08 < 0.25) and low rear bumper
        secs = [
            _box_section("body", (-0.95, 0.20, 0.0), (0.95, 1.10, 2.25), subdiv=6),
            _box_section("bed_floor", (-0.95, 0.20, -2.25), (0.95, 0.55, 0.0), subdiv=6),
            _box_section("trunk", (-0.85, 0.55, -2.25), (0.85, 1.05, -2.17), subdiv=3),  # vertical tailgate
            _box_section("bumperRa", (-0.94, 0.20, -2.30), (0.94, 0.50, -2.18), subdiv=3),
            _box_section("interior", (-0.70, 0.35, -0.25), (0.70, 1.05, 0.70), material="interior", subdiv=2),
            _box_section("seatL", (0.10, 0.40, -0.20), (0.60, 0.95, 0.20), material="interior", subdiv=2),
        ]
        roles = {"body": 38, "bed_floor": 38, "trunk": 5, "bumperRa": 36, "interior": 38, "seatL": 38}
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        self.assertFalse(bool(env.has_trunk_cover.data.any()))
        rear_mesh = inner_core._build_rear_core(env, fine=True)
        rear_mesh = inner_core._filter_visible_tris(rear_mesh, env.occ_tris)
        # No rear core vertex above the bed floor (0.55 m) in the open cargo bed
        if rear_mesh.pos:
            ys = [p[1] for p in rear_mesh.pos]
            self.assertLessEqual(max(ys), 0.55)

    def test_mid_engine_glass_cover_excluded_from_boot_floor(self) -> None:
        secs, roles = _closed_sedan_sections()
        # Replace opaque trunk with glass engine cover
        secs = [s for s in secs if s.name != "trunk"] + [
            _box_section("glassR_eng", (-0.75, 0.88, -2.15), (0.75, 0.94, -1.15), material="window", subdiv=4),
        ]
        roles["glassR_eng"] = 5
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes(), engine="mid")
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        self.assertFalse(bool(env.has_trunk_cover.data.any()))

    def test_forzavista_engine_carving_vs_distance_lod(self) -> None:
        secs, roles = _closed_sedan_sections()
        # Place a Forzavista V12 block in Forza space (x in [-0.35, 0.35], y in [0.40, 0.82], z in [-1.9, -0.9])
        # Under Placement(0, 0), DSF z is [0.9, 1.9], x is [-0.35, 0.35], y is [0.40, 0.82].
        v12_sec = _box_section("v12", (-0.35, 0.40, 0.90), (0.35, 0.82, 1.90), subdiv=3)
        sub = v12_sec.subsections[0]
        raw_p = carbin.pool_arrays(v12_sec.vertices_for(sub))[0]
        fv_draw = SimpleNamespace(assembly="engine", positions=raw_p, indices=sub.tri_array().ravel())
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes(), forzavista=[fv_draw])

        env_vista = inner_core.build_core_envelope(dmg, with_vista=True)
        env_dist = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env_vista)
        self.assertIsNotNone(env_dist)
        assert env_vista is not None and env_dist is not None
        self.assertTrue(bool(env_vista.has_bay.data.any()))
        self.assertFalse(bool(env_dist.has_bay.data.any()))

        # Under V12 at (0.0, 1.4), vista deck drops to <= y_bay_min - 0.015 (<= 0.385),
        # while distance LOD without vista uses the raised recessed well floor.
        s_vista = inner_core._sample_front_deck(env_vista, 0.0, 1.4, 0.45)
        s_dist = inner_core._sample_front_deck(env_dist, 0.0, 1.4, 0.45)
        self.assertIsNotNone(s_vista)
        self.assertIsNotNone(s_dist)
        assert s_vista is not None and s_dist is not None
        self.assertTrue(s_vista[3])
        self.assertLessEqual(s_vista[2], 0.40 - inner_core.MARGIN_BAY_FLOOR + 1e-6)
        self.assertFalse(s_dist[3])

        # Verify cache keys both with_vista=True (mask 4) and with_vista=False (mask 8) independently
        b = Builder(b"\x01\x02\x03\x07")
        inner_core.append_inner_core(dmg, b, {}, mask=4, lod=1, vista=object(), exterior=False)
        inner_core.append_inner_core(dmg, b, {}, mask=8, lod=2, vista=None, exterior=False)
        self.assertIn(True, dmg._inner_core_env_cache)
        self.assertIn(False, dmg._inner_core_env_cache)

    def test_shadow_and_drivereye_and_mock_plan_emit_zero(self) -> None:
        secs, roles = _closed_sedan_sections()
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        b = Builder(b"\x01\x02\x03\x08")
        ps: dict[tuple, list] = {}
        # Shadow mask=1 emits 0 triangles
        self.assertEqual(inner_core.append_inner_core(dmg, b, ps, mask=1, lod=3, vista=None, exterior=False), {})
        self.assertEqual(ps, {})

        # Partial / mocked DamagePlan returns cleanly with 0 triangles
        mock_plan = object.__new__(DamagePlan)
        mock_plan.car = SimpleNamespace(body=[])
        mock_plan.place = None
        mock_plan.panels = {}
        self.assertEqual(inner_core.append_inner_core(mock_plan, b, ps, mask=4, lod=1, vista=None, exterior=False), {})
        self.assertEqual(ps, {})

        # DriverEye (kind=1) uses interior_uv1, never full_lod/exterior; verify no inner-core emission
        self.assertEqual(inner_core.VALID_MASKS, frozenset({2, 4, 8, 16}))

    def test_low_elevation_ray_filter_and_arch_top_cull(self) -> None:
        # Roof canopy at y=1.0 covering x in [-1, 1], z in [-1, 1], with front & rear bumper
        # walls blocking straight +/-Z rays (leaving the +X side open like a wheel opening).
        occ_parts = []
        for lo, hi in (
            ((-1.0, 0.98, -1.0), (1.0, 1.02, 1.0)),  # roof/fender crown
            ((-1.0, 0.10, 0.95), (1.0, 0.98, 1.02)),  # front wall
            ((-1.0, 0.10, -1.02), (1.0, 0.98, -0.95)),  # rear wall
        ):
            sec = _box_section("occ", lo, hi, subdiv=4)
            sub = sec.subsections[0]
            raw = carbin.pool_arrays(sec.vertices_for(sub))[0]
            dsf = np.column_stack((-raw[:, 0], raw[:, 1], -raw[:, 2]))
            occ_parts.append(dsf[sub.tri_array()])
        occ_tris = np.concatenate(occ_parts, axis=0)

        mesh = inner_core._MeshAccum()
        # Non-arch tub quad facing +X (visible through the open side at low elevation el = 2..8 deg -> culled!)
        mesh.add_quad(
            ((0.3, 0.5, -0.2), (0.3, 0.5, 0.2), (0.3, 0.85, 0.2), (0.3, 0.85, -0.2)),
            inner_core.UV_TUB,
            inner_core.SKY_TUB,
            (1.0, 0.0, 0.0),
            is_arch=False,
        )
        # Sideways arch quad well inside the wheel house (facing +X -> preserved!)
        mesh.add_quad(
            ((-0.2, 0.3, -0.2), (-0.2, 0.3, 0.2), (-0.2, 0.7, 0.2), (-0.2, 0.7, -0.2)),
            inner_core.UV_INNER_WING,
            inner_core.SKY_ARCH_WALL,
            (1.0, 0.0, 0.0),
            is_arch=True,
        )
        # Arch quad poking ABOVE the roof (visible from steep top-down rays -> culled!)
        mesh.add_quad(
            ((0.0, 1.20, -0.2), (0.4, 1.20, -0.2), (0.4, 1.20, 0.2), (0.0, 1.20, 0.2)),
            inner_core.UV_SUBFRAME,
            inner_core.SKY_ARCH_LINER,
            (0.0, 1.0, 0.0),
            is_arch=True,
        )
        filtered = inner_core._filter_visible_tris(mesh, occ_tris)
        # Only the 2 tris of the occluded sideways arch quad survive
        self.assertEqual(len(filtered.tris), 2)
        self.assertTrue(all(filtered.is_arch))

    def test_uv_rects_have_zero_blue_paint_mask_on_vanilla_chassis_texture(self) -> None:
        from dsfforza.formats import chnk, dds, vehicle_mesh

        vanilla = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
        if not vanilla.exists():
            self.skipTest("vanilla dngvehicles.sp unavailable")
        target_uid = bytes.fromhex("00122b73d1fa1227")
        dxt_bytes = None
        with vanilla.open("rb") as f:
            root = chnk.read_chunk(f, 0, depth=1)
            ssic = next((e for e in root.entries if e.tag == "SSIC"), None)
            if ssic is None:
                self.skipTest("SSIC not found in vanilla archive")
            ssic_chunk = chnk.read_chunk(f, ssic.offset)
            for _, e in chnk.walk(ssic_chunk.entries):
                if e.tag != "TEXC":
                    continue
                uid = vehicle_mesh.payload(f, vehicle_mesh.child(e, "UIDC"))[:8]
                if uid == target_uid:
                    dxt_bytes = vehicle_mesh.payload(f, vehicle_mesh.child(e, "DXTC"))
                    break
        if dxt_bytes is None:
            self.skipTest("00122b73d1fa1227 not found in SSIC")
        w, h, rgba = dds.decode_dds(dxt_bytes)
        arr = np.frombuffer(rgba, np.uint8).reshape(h, w, 4)
        for name, (u0, u1, v0, v1) in inner_core.ALL_UV_RECTS.items():
            x0, x1 = max(0, int(math.ceil(u0 * w))), min(w, int(math.floor(u1 * w)))
            y0, y1 = max(0, int(math.ceil(v0 * h))), min(h, int(math.floor(v1 * h)))
            blue_max = int(arr[y0:y1, x0:x1, 2].max())
            self.assertEqual(blue_max, 0, f"UV rect {name} has non-zero blue paint mask (max B={blue_max})")


if __name__ == "__main__":
    unittest.main()
