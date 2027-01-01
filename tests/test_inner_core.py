"""Unit tests for procedural recessed GLOBAL_Chassis inner core & wheel-well housings."""

from __future__ import annotations

import math
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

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

    def test_front_struct_fh4_feeds_y_floor_not_has_bay(self) -> None:
        # Hollow upper hood skin (no bottom in body under hood) + flat front_struct_fh4 underbody tray
        secs = [
            _box_section("body", (-0.90, 0.12, -2.10), (0.90, 0.90, 0.70), subdiv=6),
            _box_section("hooda", (-0.75, 0.84, 0.70), (0.75, 0.88, 2.05), subdiv=6),
            _box_section("front_struct_fh4", (-0.60, 0.10, 0.72), (0.60, 0.12, 1.95), subdiv=4),
            _box_section("bumperFa", (-0.90, 0.12, 1.95), (0.90, 0.65, 2.15), subdiv=4),
            _box_section("interior", (-0.65, 0.25, -0.80), (0.65, 1.10, 0.55), material="interior", subdiv=2),
        ]
        roles = {"body": 38, "hooda": 4, "front_struct_fh4": 37, "bumperFa": 35, "interior": 38}
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes(), engine="mid")
        env = inner_core.build_core_envelope(dmg, with_vista=True)
        self.assertIsNotNone(env)
        assert env is not None
        # front_struct_fh4 must NOT mark has_bay
        self.assertFalse(bool(env.has_bay.data.any()))
        # y_floor under the hood must reflect the low front_struct_fh4 tray (~0.10), NOT hooda (~0.84)
        yf = env.y_floor.get(0.0, 1.35)
        self.assertTrue(math.isfinite(yf))
        self.assertLess(yf, 0.20)
        # Front deck sits at the car's own front axle hub height inside the well and rises to y_top outboard
        sample = inner_core._sample_front_deck(env, 0.0, 1.35, 0.45, 0.70)
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertFalse(sample[3])
        hub_y = inner_core._front_axle_hub_y(env)
        self.assertIsNotNone(hub_y)
        assert hub_y is not None
        expected_well = inner_core._clamp(hub_y, sample[0], sample[1])
        self.assertAlmostEqual(sample[2], expected_well, places=6)
        self.assertGreater(sample[1], sample[0] + 0.50)
        apron_sample = inner_core._sample_front_deck(env, 0.70, 1.35, 0.45, 0.70)
        self.assertIsNotNone(apron_sample)
        assert apron_sample is not None
        self.assertAlmostEqual(apron_sample[2], apron_sample[1], places=6)
        front_mesh = inner_core._build_front_core(env, fine=True)
        self.assertGreater(len(front_mesh.tris), 40)

    def test_single_sided_filter_preserves_backface_culled_walls(self) -> None:
        # Roof canopy + front/rear walls, open on +X (like a wheel opening).
        occ_parts = []
        for lo, hi in (
            ((-1.0, 0.98, -1.0), (1.0, 1.02, 1.0)),
            ((-1.0, 0.10, 0.95), (1.0, 0.98, 1.02)),
            ((-1.0, 0.10, -1.02), (1.0, 0.98, -0.95)),
        ):
            sec = _box_section("occ", lo, hi, subdiv=4)
            sub = sec.subsections[0]
            raw = carbin.pool_arrays(sec.vertices_for(sub))[0]
            dsf = np.column_stack((-raw[:, 0], raw[:, 1], -raw[:, 2]))
            occ_parts.append(dsf[sub.tri_array()])
        occ_tris = np.concatenate(occ_parts, axis=0)

        mesh = inner_core._MeshAccum()
        # Wall facing -X (its back face points toward the open +X side, so D3DCULL_CW back-face
        # culling hides it from +X, while -X is closed by the opposite wall if added — add a -X wall!)
        occ_neg_x = _box_section("occ_nx", (-1.02, 0.10, -1.0), (-0.95, 0.98, 1.0), subdiv=4)
        sub_nx = occ_neg_x.subsections[0]
        raw_nx = carbin.pool_arrays(occ_neg_x.vertices_for(sub_nx))[0]
        dsf_nx = np.column_stack((-raw_nx[:, 0], raw_nx[:, 1], -raw_nx[:, 2]))
        occ_tris = np.concatenate((occ_tris, dsf_nx[sub_nx.tri_array()]), axis=0)

        # Facing -X (front face occluded by -X wall; back face exposed to open +X -> MUST survive!)
        mesh.add_quad(
            ((0.3, 0.4, -0.2), (0.3, 0.8, -0.2), (0.3, 0.8, 0.2), (0.3, 0.4, 0.2)),
            inner_core.UV_TUB,
            inner_core.SKY_TUB,
            (-1.0, 0.0, 0.0),
            is_arch=False,
        )
        # Facing +X (front face directly visible through open +X -> MUST be culled!)
        mesh.add_quad(
            ((0.3, 0.4, -0.2), (0.3, 0.4, 0.2), (0.3, 0.8, 0.2), (0.3, 0.8, -0.2)),
            inner_core.UV_TUB,
            inner_core.SKY_TUB,
            (1.0, 0.0, 0.0),
            is_arch=False,
        )
        filtered = inner_core._filter_visible_tris(mesh, occ_tris)
        self.assertEqual(len(filtered.tris), 2)
        self.assertTrue(all(n[0] < -0.9 for n in filtered.nrm))

    def test_clean_quantized_tris_drops_degenerate_and_fixes_f1_flip(self) -> None:
        p0 = np.array(
            [
                # Tri 0: valid at p0, flips at p1 (vert 2 crosses edge 0-1) -> fixable by pulling p1
                [0.0, 0.0, 0.0],
                [0.2, 0.0, 0.0],
                [0.1, 0.0, 0.2],
                # Tri 1: degenerate quantized p0_q (all 3 quantize to same point) -> dropped
                [0.5, 0.5, 0.5],
                [0.5001, 0.5, 0.5],
                [0.5, 0.5, 0.5001],
                # Tri 2: inverted winding relative to n0 at p0_q -> dropped
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.2],
                [1.2, 0.0, 0.0],
                # Tri 3: flips at p1 and check_verts_fn rejects pull -> dropped
                [2.0, 0.0, 0.0],
                [2.2, 0.0, 0.0],
                [2.1, 0.0, 0.2],
            ],
            dtype=np.float64,
        )
        p1 = p0.copy()
        p1[2, 2] = -0.2  # flips tri 0 across edge 0-1
        p1[11, 2] = -0.2  # flips tri 3 across edge 9-10
        n0 = np.tile(np.array([0.0, -1.0, 0.0]), (12, 1))
        valid_v = np.ones(12, dtype=bool)
        tris = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (9, 10, 11)]

        def check_fn(v_idx: np.ndarray, _cand_q: np.ndarray) -> np.ndarray:
            return v_idx < 9  # allow pull on tri 0, reject pull on tri 3

        p1_clean, kept = inner_core._clean_quantized_tris(p0, p1, n0, valid_v, tris, check_verts_fn=check_fn)
        self.assertEqual(kept, [(0, 1, 2)])
        p0_q = np.clip(np.rint(p0 * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
        p1_q = p1_clean.astype("<f2").astype(np.float64)
        cr0 = np.cross(p0_q[1] - p0_q[0], p0_q[2] - p0_q[0])
        cr1 = np.cross(p1_q[1] - p1_q[0], p1_q[2] - p1_q[0])
        self.assertGreater(float(np.dot(cr0, n0[0])), 0.0)
        self.assertGreater(float(np.dot(cr1, cr0)), 0.0)

    def test_fh4_legacy_host_4wheel_and_6wheel_scene_extraction_never_uses_donor_upvh(self) -> None:
        from dsfforza.convert.forza2dsf.car import CarDims

        # Build a synthetic FH4 6-wheeler (middle_axle present) with bogus donor UPVH bytes
        dims_6x6 = CarDims(
            wheelbase=4.20,
            mid_z=0.0,
            track_outer=2.04,
            radius=0.47,
            tyre_width=0.35,
            source="test",
            ride_height=0.63,
            rear_track_outer=2.04,
            tyre_centre=(0.0, 0.0, 0.0),
            middle_axle=(2.04, 1.00),
            anchor_front_width=0.315,
            anchor_rear_width=0.315,
        )
        scene_6x6 = SimpleNamespace(dims=dims_6x6, tyres=None, rear_wheel=None)
        car_6x6 = SimpleNamespace(name="SYN_6x6_18", wheel=[], scene=scene_6x6, folder=None)
        dmg_6x6 = SimpleNamespace(
            car=car_6x6,
            place=Placement(dy=0.50, dz=0.10),
            _hf_panel_boxes={},
            upvh=b"invalid-donor-should-never-be-read",
        )
        wheels = inner_core.extract_wheels(dmg_6x6)
        self.assertEqual(len(wheels), 6)
        zs = sorted({round(w.hz, 3) for w in wheels})
        self.assertEqual(zs, [-2.0, -0.9, 2.2])
        self.assertEqual(sum(1 for w in wheels if w.is_front), 2)
        self.assertEqual(sum(1 for w in wheels if not w.is_front), 4)

        # FH4 scene without dims/spindles/db must return () rather than donor UPVH
        scene_empty = SimpleNamespace(tyres=None, rear_wheel=None)
        car_empty = SimpleNamespace(name="__NO_SUCH_FH4_CAR__", wheel=[], scene=scene_empty, folder=None)
        dmg_empty = SimpleNamespace(
            car=car_empty,
            place=Placement(dy=0.0, dz=0.0),
            _hf_panel_boxes={},
            upvh=b"x" * 256,
        )
        self.assertEqual(inner_core.extract_wheels(dmg_empty), ())

    def test_shared_base_envelope_and_mesh_cache_reuse(self) -> None:
        secs, roles = _closed_sedan_sections()
        v12_sec = _box_section("v12", (-0.30, 0.42, 0.95), (0.30, 0.80, 1.85), subdiv=3)
        sub = v12_sec.subsections[0]
        raw_p = carbin.pool_arrays(v12_sec.vertices_for(sub))[0]
        fv_draw = SimpleNamespace(assembly="engine", positions=raw_p, indices=sub.tri_array().ravel())
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes(), forzavista=[fv_draw])

        b = Builder(b"\x01\x02\x03\x09")
        c4 = inner_core.append_inner_core(dmg, b, {}, mask=4, lod=1, vista=object(), exterior=False)
        c8 = inner_core.append_inner_core(dmg, b, {}, mask=8, lod=2, vista=None, exterior=False)
        c16 = inner_core.append_inner_core(dmg, b, {}, mask=16, lod=3, vista=None, exterior=False)
        c2 = inner_core.append_inner_core(dmg, b, {}, mask=2, lod=1, vista=object(), exterior=True)

        # Shared CoreBaseEnvelope and crushed_cache across vista=True and vista=False
        self.assertIsNotNone(dmg._inner_core_base_env)
        self.assertIs(dmg._inner_core_env_cache[True].crushed_cache, dmg._inner_core_env_cache[False].crushed_cache)
        # mask=2 reuses mask=4's exact filtered & clamped count; mask=16 reuses mask=8's
        self.assertEqual(c2["total_tris"], c4["total_tris"])
        self.assertEqual(c16["total_tris"], c8["total_tris"])
        # Only f=1.0 rasterizes outer shell; intermediate fracs are interpolated
        self.assertIn((0, 1.0), dmg._inner_core_base_env.crushed_cache)
        self.assertIn((0, 0.5), dmg._inner_core_base_env.crushed_cache)

    def test_zero_v12_occlusion_full_height_radiator_and_dark_arch_wall(self) -> None:
        secs, roles = _closed_sedan_sections()
        v12_sec = _box_section("v12", (-0.30, 0.45, 1.00), (0.30, 0.84, 1.75), subdiv=3)
        sub = v12_sec.subsections[0]
        raw_p = carbin.pool_arrays(v12_sec.vertices_for(sub))[0]
        fv_draw = SimpleNamespace(assembly="engine", positions=raw_p, indices=sub.tri_array().ravel())
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes(), forzavista=[fv_draw])

        env = inner_core.build_core_envelope(dmg, with_vista=True)
        self.assertIsNotNone(env)
        assert env is not None
        front = inner_core._build_front_core(env, fine=True)
        pos = np.asarray(front.pos, dtype=np.float64)
        tris = np.asarray(front.tris, dtype=np.int64)
        nrm = np.asarray(front.nrm, dtype=np.float64)
        # Every upward-facing (+Y) front deck triangle overlapping the V12 footprint must sit
        # strictly below y_v12_min - MARGIN_BAY_FLOOR (0.45 - 0.015 = 0.435 m) -> 0% V12 occlusion.
        for a, b, c in tris.tolist():
            if nrm[a, 1] <= 0.5:
                continue
            pts_t = pos[[a, b, c]]
            if (
                pts_t[:, 0].max() > -0.30
                and pts_t[:, 0].min() < 0.30
                and pts_t[:, 2].max() > 1.00
                and pts_t[:, 2].min() < 1.75
            ):
                self.assertLessEqual(float(pts_t[:, 1].max()), 0.45 - inner_core.MARGIN_BAY_FLOOR + 1e-4)

        # Full-height front radiator wall (+Z) reaches near y_top (well above the 30% recessed floor)
        rad_ys = [pos[v, 1] for a, b, c in tris.tolist() if nrm[a, 2] > 0.8 and pos[a, 2] > 1.80 for v in (a, b, c)]
        self.assertTrue(rad_ys)
        self.assertGreater(max(rad_ys), 0.75)

        # Dark inboard wheel-well arch wall uses UV_SUBFRAME + SKY_ARCH_LINER (0.18)
        ww = inner_core._build_wheel_well(env, 0, fine=True)
        u0, u1, v0, v1 = inner_core.UV_SUBFRAME
        wall_verts = [i for i, n in enumerate(ww.nrm) if abs(n[0]) > 0.9]
        self.assertTrue(wall_verts)
        for i in wall_verts:
            u, v = ww.uv0[i]
            self.assertTrue(u0 <= u <= u1 and v0 <= v <= v1)
            self.assertAlmostEqual(ww.sky[i], inner_core.SKY_ARCH_LINER)

    def test_lateral_x_side_crush_clamping_and_validation(self) -> None:
        secs, roles = _closed_sedan_sections()
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        # Vertices between firewall (0.65) and front wheel (1.01), just inside +/-0.95 outer walls,
        # with synthetic p1 pushed outward past +/-0.95 to +/-0.99.
        p0 = np.array([[0.85, 0.50, 0.85], [-0.85, 0.50, 0.85]], dtype=np.float64)
        p1 = np.array([[0.99, 0.50, 0.85], [-0.99, 0.50, 0.85]], dtype=np.float64)
        roles_v = np.array([37, 37], dtype=np.int32)
        p0_s, p1_c, valid = inner_core._tighten_and_validate_fracs(dmg, None, env, p0, p1, roles_v, [], is_front=True)
        self.assertTrue(bool(valid.all()))
        # Clamped strictly inside crushed x_side_pos/neg across f in {0.25, 0.5, 0.75, 1.0}
        sh1 = inner_core._crushed_shell_grids(dmg, None, env, 1.0)
        xp1 = sh1.x_side_pos.get(float(p1_c[0, 1]), float(p1_c[0, 2]))
        xn1 = sh1.x_side_neg.get(float(p1_c[1, 1]), float(p1_c[1, 2]))
        self.assertLessEqual(float(p1_c[0, 0]), xp1 - inner_core.MARGIN_CRUSH + 1e-4)
        self.assertGreaterEqual(float(p1_c[1, 0]), xn1 + inner_core.MARGIN_CRUSH - 1e-4)
        self.assertLessEqual(float(p0_s[0, 0]), 0.85 + 1e-6)
        # Unclamped lateral poke-through is rejected by _validate_quantized_verts
        bp, bn = inner_core._side_bounded_masks(env, p0)
        v_bad = inner_core._validate_quantized_verts(env, [(1.0, sh1)], p0, p1, bp, bn, [], 0.40, is_front=True)
        self.assertFalse(bool(v_bad.any()))

    def test_translucent_lamp_glass_excluded_from_occluders_and_underbody_coupled(self) -> None:
        # Translucent lamp lenses/covers classify as (TEXTURED, LIGHTS) but must NOT act as opaque occluders.
        for mat in (
            "detail_glass_clear",
            "detail_glass_red",
            "detail_glass_fh4",
            "lights_gls_hidhead",
            "lights_gls_tail_light",
        ):
            self.assertFalse(inner_core._is_occluder_mat(mat), f"{mat} should not occlude intact visibility rays")
        for mat in ("carpaint", "black", "grille1", "interior"):
            self.assertTrue(inner_core._is_occluder_mat(mat), f"{mat} should occlude intact visibility rays")

        # When a cell's +Y deck quad is visible from outside (culled), its coupled -Y underbody quad is dropped too.
        occ = _box_section("occ", (-1.0, 0.0, -1.0), (1.0, 0.05, 1.0), subdiv=2)
        sub = occ.subsections[0]
        raw = carbin.pool_arrays(occ.vertices_for(sub))[0]
        occ_tris = np.column_stack((-raw[:, 0], raw[:, 1], -raw[:, 2]))[sub.tri_array()]
        mesh = inner_core._MeshAccum()
        d_tris = mesh.add_quad(
            ((-0.2, 0.5, -0.2), (0.2, 0.5, -0.2), (0.2, 0.5, 0.2), (-0.2, 0.5, 0.2)),
            inner_core.UV_TUB,
            inner_core.SKY_TUB,
            (0.0, 1.0, 0.0),
        )
        u_tris = mesh.add_quad(
            ((-0.2, 0.2, -0.2), (-0.2, 0.2, 0.2), (0.2, 0.2, 0.2), (0.2, 0.2, -0.2)),
            inner_core.UV_SUBFRAME,
            inner_core.SKY_UNDERBODY,
            (0.0, -1.0, 0.0),
        )
        for ui in u_tris:
            mesh.underbody_of[ui] = d_tris
        filtered = inner_core._filter_visible_tris(mesh, occ_tris)
        self.assertEqual(len(filtered.tris), 0)

    def test_full_triangle_tyre_cylinder_rejection_when_all_vertices_outside(self) -> None:
        # Wheel cylinder centered at (0.76, 0.34, 1.35), radius=0.34, half_width=0.12 (x in [0.64, 0.88]).
        cyl = (0.76, 0.34, 1.35, 0.34, 0.12)
        # Triangle 0: all 3 vertices sit strictly OUTSIDE the cylinder (x < 0.64 or z > 1.75),
        # yet the edge between v0=(0.76, 0.34, 1.75) and v1=(0.76, 0.34, 0.95) passes straight
        # through the cylinder center (y=0.34, z=1.35) -> distance = 0.0!
        # Triangle 1: all 3 vertices sit outside AND all 3 edges miss the cylinder circle,
        # yet the triangle interior passes straight through the cylinder axis -> distance = 0.0!
        # Triangle 2: strictly clear at f=0, but slices through the cylinder at f=0.5 during crush!
        # Triangle 3: strictly clear across all f in [0, 1].
        p0 = np.array(
            [
                # Tri 0 (edge slices cylinder at f=0)
                [0.76, 0.34, 1.75],
                [0.76, 0.34, 0.95],
                [0.76, 0.85, 1.35],
                # Tri 1 (interior slices cylinder at f=0; vertices & edges outside r=0.34)
                [0.76, -0.30, 1.35],
                [0.76, 0.85, 0.60],
                [0.76, 0.85, 2.10],
                # Tri 2 (clear at f=0 at z=1.80..1.90, crushes into z=1.20..1.80 slicing cylinder at f=1)
                [0.76, 0.34, 1.80],
                [0.76, 0.34, 1.90],
                [0.76, 0.60, 1.85],
                # Tri 3 (strictly clear everywhere: x=0.20 well inboard of x_lo=0.64)
                [0.20, 0.20, 1.20],
                [0.20, 0.20, 1.50],
                [0.20, 0.50, 1.35],
            ],
            dtype=np.float64,
        )
        p1 = p0.copy()
        p1[6, 2] = 0.95  # tri 2 edge crosses cylinder during crush
        # Verify all 3 vertices of tri 0, tri 1, tri 2 are strictly outside the cylinder at f=0 and f=1
        for arr in (p0, p1):
            for v in arr:
                in_x = abs(v[0] - cyl[0]) < cyl[4]
                in_r = math.hypot(v[1] - cyl[1], v[2] - cyl[2]) < cyl[3]
                self.assertFalse(in_x and in_r)
        # Direct exact distance check on tri 0 (edge) and tri 1 (interior)
        self.assertLess(
            inner_core._tri_x_slab_yz_d2(tuple(p0[0]), tuple(p0[1]), tuple(p0[2]), 0.64, 0.88, 0.34, 1.35),
            1e-9,
        )
        self.assertLess(
            inner_core._tri_x_slab_yz_d2(tuple(p0[3]), tuple(p0[4]), tuple(p0[5]), 0.64, 0.88, 0.34, 1.35),
            1e-9,
        )

        # Build normals matching each triangle's actual winding
        tris = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (9, 10, 11)]
        n0 = np.zeros_like(p0)
        for a, b, c in tris:
            cr = np.cross(p0[b] - p0[a], p0[c] - p0[a])
            n0[[a, b, c]] = cr / np.linalg.norm(cr)
        valid_v = np.ones(len(p0), dtype=bool)
        # Reject pull on tri 2 so it must be dropped too
        _, kept = inner_core._clean_quantized_tris(
            p0,
            p1,
            n0,
            valid_v,
            tris,
            check_verts_fn=lambda v_idx, _q: np.zeros(len(v_idx), dtype=bool),
            real_cyls=[cyl],
        )
        self.assertEqual(kept, [(9, 10, 11)])
        # Now allow pull on tri 2 -> tri 2 is retracted to stay tyre-clear across all 101 fractions!
        p1_pulled, kept_pull = inner_core._clean_quantized_tris(
            p0,
            p1,
            n0,
            valid_v,
            tris,
            check_verts_fn=lambda v_idx, _q: np.ones(len(v_idx), dtype=bool),
            real_cyls=[cyl],
        )
        self.assertEqual(kept_pull, [(6, 7, 8), (9, 10, 11)])
        p0_q = np.clip(np.rint(p0 * POSITION_UNITS), -32768.0, 32767.0).astype(np.float64) / POSITION_UNITS
        p1_q = p1_pulled.astype("<f2").astype(np.float64)
        self.assertFalse(inner_core._tri_hits_cyls_motion(p0_q, p1_q, (6, 7, 8), [cyl]))

    def test_continuous_101_fraction_envelope_and_no_vacated_inf_holes(self) -> None:
        secs, roles = _closed_sedan_sections()
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        dense = inner_core._dense_crushed_shells(dmg, None, env)
        # Every cell finite at f=0 must remain finite at ALL 101 fractions including f=1.0 (zero inf holes)
        for g0, stack in (
            (env.y_ceil.data, dense.y_ceil),
            (env.z_front_inner.data, dense.z_front_inner),
            (env.z_rear_inner.data, dense.z_rear_inner),
            (env.x_side_pos.data, dense.x_side_pos),
            (env.x_side_neg.data, dense.x_side_neg),
        ):
            fin0 = np.isfinite(g0)
            self.assertTrue(bool(np.isfinite(stack[:, fin0]).all()), "Vacated cell turned non-finite at f > 0")

        # Encoded closed-sedan inner core must have 0.00 mm violation across all 101 fractions f=0.00..1.00
        b = Builder(b"\x01\x02\x03\x0a")
        ps: dict[tuple, list] = {}
        inner_core.append_inner_core(dmg, b, ps, mask=4, lod=1, vista=None, exterior=False)
        for pair, subs in ps.items():
            is_front = pair == (0, 1)
            for s in subs:
                p0, p1, _, _, _ = _decode_stride28_sub(b, s)
                bp, bn = inner_core._side_bounded_masks(env, p0)
                for k in range(101):
                    f = k / 100.0
                    pf = (1.0 - f) * p0 + f * p1
                    sh = env if k == 0 else inner_core._crushed_shell_grids(dmg, None, env, f)
                    yc = sh.y_ceil.sample_arr(pf[:, 0], pf[:, 2])
                    m = np.isfinite(yc)
                    if m.any():
                        self.assertLessEqual(float((pf[m, 1] - yc[m]).max()), 0.0)
                    xp = sh.x_side_pos.sample_arr(pf[:, 1], pf[:, 2])
                    mp = bp & np.isfinite(xp)
                    if mp.any():
                        self.assertLessEqual(float((pf[mp, 0] - xp[mp]).max()), 0.0)
                    xn = sh.x_side_neg.sample_arr(pf[:, 1], pf[:, 2])
                    mn = bn & np.isfinite(xn)
                    if mn.any():
                        self.assertLessEqual(float((xn[mn] - pf[mn, 0]).max()), 0.0)
                    if is_front:
                        zf = sh.z_front_inner.sample_arr(pf[:, 0], pf[:, 1])
                        mz = np.isfinite(zf)
                        if mz.any():
                            self.assertLessEqual(float((pf[mz, 2] - zf[mz]).max()), 0.0)
                    else:
                        zr = sh.z_rear_inner.sample_arr(pf[:, 0], pf[:, 1])
                        mz = np.isfinite(zr)
                        if mz.any():
                            self.assertLessEqual(float((zr[mz] - pf[mz, 2]).max()), 0.0)

    def test_single_sided_occluder_winding_per_lod_occluders_and_no_cross_lod_interference(self) -> None:
        # 1. Single-sided D3DCULL_CW occluder test: reversing occluder winding changes visibility
        # on BOTH native BodySkyBvh and pure-Python fallback.
        cand = np.array([[[0.0, 0.0, 0.0], [0.0, 0.0, 0.4], [0.4, 0.0, 0.0]]], dtype=np.float64)  # normal +Y
        # Front-facing occluder above cand (normal +Y, facing camera at +Y) covering cand completely
        occ_front = np.array([[[-1.0, 0.5, -1.0], [-1.0, 0.5, 2.0], [2.0, 0.5, -1.0]]], dtype=np.float64)
        # Reversed (back-facing) occluder (normal -Y, culled by D3DCULL_CW from +Y)
        occ_back = occ_front[:, [0, 2, 1]]
        up_dir = np.array([[0.0, 1.0, 0.0]], dtype=np.float64)

        # Native path (if loaded)
        self.assertEqual(float(inner_core._ray_visibility_hits(cand, occ_front, up_dir)[0]), 0.0)
        self.assertGreater(float(inner_core._ray_visibility_hits(cand, occ_back, up_dir)[0]), 0.9)
        # Pure-Python fallback (force body_sky_bvh_create -> None)
        with patch("dsfforza._accel.body_sky_bvh_create", return_value=None):
            self.assertEqual(float(inner_core._ray_visibility_hits(cand, occ_front, up_dir)[0]), 0.0)
            self.assertGreater(float(inner_core._ray_visibility_hits(cand, occ_back, up_dir)[0]), 0.9)

        # 2. Per-LOD occluders: m8 (lod=2) must use lod=2 body occluders, NOT lod=1!
        secs_1, roles = _closed_sedan_sections()
        open_top_lod2 = _box_section(
            "body_l2", (-0.95, 0.12, -2.25), (0.95, 0.92, 2.25), lod=2, subdiv=4, open_top=True
        )
        secs_multi = [*secs_1, open_top_lod2]
        roles_multi = {**roles, "body_l2": 38}
        dmg = _make_synthetic_plan(secs_multi, roles_multi, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        lod_res, occ_lod2 = inner_core._lod_occ_tris(dmg, env, 2)
        self.assertEqual(lod_res, 2)
        self.assertGreater(len(occ_lod2), 0)
        self.assertNotEqual(len(occ_lod2), len(env.occ_tris))

        # 3. Fine/coarse non-interference: fine filtered count via _get_filtered_meshes matches
        # independent single-LOD _batch_filter_meshes identically.
        _, f_cached, r_cached = inner_core._get_filtered_meshes(dmg, env, with_vista=False, fine=True, lod=1)
        f_raw, r_raw = inner_core._build_unfiltered_pair(env, fine=True)
        f_indep, r_indep = inner_core._batch_filter_meshes([f_raw, r_raw], env.occ_tris)
        self.assertEqual(len(f_cached.tris), len(f_indep.tris))
        self.assertEqual(len(r_cached.tris), len(r_indep.tris))

    def test_underbody_parent_coupling_survives_compaction_and_quantized_cleanup(self) -> None:
        mesh = inner_core._MeshAccum()
        # Quad A: +Y deck at y=0.50 (kept by ray filter, then dropped by quantized cleanup via valid_v=False)
        deck_a = mesh.add_quad(
            ((-0.2, 0.50, 0.0), (0.2, 0.50, 0.0), (0.2, 0.50, 0.4), (-0.2, 0.50, 0.4)),
            inner_core.UV_TUB,
            inner_core.SKY_TUB,
            (0.0, 1.0, 0.0),
        )
        # Quad B: +Y deck at y=0.50 (survives both ray filter and quantized cleanup)
        deck_b = mesh.add_quad(
            ((0.4, 0.50, 0.0), (0.8, 0.50, 0.0), (0.8, 0.50, 0.4), (0.4, 0.50, 0.4)),
            inner_core.UV_TUB,
            inner_core.SKY_TUB,
            (0.0, 1.0, 0.0),
        )
        # Coupled -Y underbody quads at y=0.20 (both valid at quantized cleanup)
        inner_core._emit_underbody_quad(
            mesh,
            (-0.2, 0.20, 0.50, 0.50, 0.0),
            (0.2, 0.20, 0.50, 0.50, 0.0),
            (0.2, 0.20, 0.50, 0.50, 0.4),
            (-0.2, 0.20, 0.50, 0.50, 0.4),
            deck_a,
        )
        inner_core._emit_underbody_quad(
            mesh,
            (0.4, 0.20, 0.50, 0.50, 0.0),
            (0.8, 0.20, 0.50, 0.50, 0.0),
            (0.8, 0.20, 0.50, 0.50, 0.4),
            (0.4, 0.20, 0.50, 0.50, 0.4),
            deck_b,
        )
        # Extra dummy tri 8 dropped during _compact_mesh so compaction actually runs and remaps indices
        extra = mesh.add_quad(
            ((-0.9, 0.50, 0.0), (-0.7, 0.50, 0.0), (-0.7, 0.50, 0.2), (-0.9, 0.50, 0.2)),
            inner_core.UV_TUB,
            inner_core.SKY_TUB,
            (0.0, 1.0, 0.0),
        )
        compacted = inner_core._compact_mesh(mesh, set(extra))
        # Parent links must survive compaction!
        self.assertEqual(len(compacted.underbody_of), 4)

        p0 = np.asarray(compacted.pos, dtype=np.float64)
        n0 = np.asarray(compacted.nrm, dtype=np.float64)
        valid_v = np.ones(len(p0), dtype=bool)
        # Invalidate one vertex of deck_a's first tri only -> deck_a[0] drops, deck_a[1] survives!
        # Wait: invalidate all vertices of deck_a (x <= 0.25 and y > 0.4) -> both deck_a tris drop!
        valid_v[(p0[:, 0] < 0.25) & (p0[:, 1] > 0.40)] = False
        _, kept = inner_core._clean_quantized_tris(
            p0, p0.copy(), n0, valid_v, compacted.tris, underbody_of=compacted.underbody_of
        )
        # Only Quad B's 2 deck tris + 2 underbody tris survive; 0 orphaned underbody tris from Quad A!
        self.assertEqual(len(kept), 4)
        kept_xs = [p0[v, 0] for tri in kept for v in tri]
        self.assertGreaterEqual(min(kept_xs), 0.39)

    def test_bare_mock_safety(self) -> None:
        m_dmg = Mock()
        m_builder = Mock()
        self.assertEqual(inner_core.extract_wheels(m_dmg), ())
        self.assertIsNone(inner_core.build_base_envelope(m_dmg))
        self.assertIsNone(inner_core.build_core_envelope(m_dmg, with_vista=False))
        self.assertEqual(inner_core.append_inner_core(m_dmg, m_builder, {}, mask=4, lod=1), {})
        # Also test real dmg with bare Mock() builder
        secs, roles = _closed_sedan_sections()
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        self.assertEqual(inner_core.append_inner_core(dmg, m_builder, {}, mask=4, lod=1), {})

    def test_analytic_quadratic_winding_catches_midpoint_collapse(self) -> None:
        # Reproduce an endpoint-positive triangle that collapses to zero area near f ~ 0.31
        # and flips sign in the interior (like 343_Warthog_15 m4 tri 50 at f = 0.309859):
        # At f = 0: e1 = (1, 0, 0), e2 = (0, 0, 1) -> c0 = (0, -1, 0)
        # At f = 1: e1 = (-2.2, 0, 0), e2 = (0, 0, -2.2) -> c1 = (0, -4.84, 0) (SAME sign as c0!)
        # Yet at f = 1 / 3.2 = 0.3125, BOTH edges hit zero simultaneously -> area collapses!
        # Slightly offset e2's zero to f = 0.45 so q(f) goes strictly NEGATIVE between 0.31 and 0.45!
        p0 = np.array(
            [
                [0.0, 0.0, 0.0],
                [0.4, 0.0, 0.0],
                [0.0, 0.0, 0.4],
                # Second identical triangle where check_verts_fn forbids pulling -> must be dropped
                [1.0, 0.0, 0.0],
                [1.4, 0.0, 0.0],
                [1.0, 0.0, 0.4],
            ],
            dtype=np.float64,
        )
        p1 = np.array(
            [
                [0.0, 0.0, 0.0],
                [-0.88, 0.0, 0.0],  # e1_x = 0.4 - 1.28 f -> zero at f = 0.3125
                [0.0, 0.0, -0.48],  # e2_z = 0.4 - 0.88 f -> zero at f = 0.4545
                [1.0, 0.0, 0.0],
                [0.12, 0.0, 0.0],
                [1.0, 0.0, -0.48],
            ],
            dtype=np.float64,
        )
        n0 = np.tile(np.array([0.0, -1.0, 0.0]), (6, 1))
        t_arr = np.array([[0, 1, 2], [3, 4, 5]], dtype=np.int64)
        cr0 = np.cross(p0[t_arr[:, 1]] - p0[t_arr[:, 0]], p0[t_arr[:, 2]] - p0[t_arr[:, 0]])
        cr1 = np.cross(p1[t_arr[:, 1]] - p1[t_arr[:, 0]], p1[t_arr[:, 2]] - p1[t_arr[:, 0]])
        # Sanity: BOTH endpoints have strictly positive dot(cr1, cr0)!
        self.assertTrue(bool(((cr1 * cr0).sum(axis=1) > 0.0).all()))
        # Analytic quadratic detector must flag BOTH triangles!
        bad = inner_core._tris_winding_bad_continuous(p0, p1, t_arr, cr0)
        self.assertTrue(bool(bad.all()))

        # Allow pull on tri 0 (v < 3), reject pull on tri 1 (v >= 3)
        p1_out, kept = inner_core._clean_quantized_tris(
            p0,
            p1,
            n0,
            np.ones(6, dtype=bool),
            [(0, 1, 2), (3, 4, 5)],
            check_verts_fn=lambda v_idx, _q: v_idx < 3,
        )
        self.assertEqual(kept, [(0, 1, 2)])
        p0_q = np.clip(np.rint(p0 * inner_core.POSITION_UNITS), -32768.0, 32767.0) / inner_core.POSITION_UNITS
        p1_q = p1_out.astype("<f2").astype(np.float64)
        # Surviving triangle must have strictly positive q(f) for EVERY f in [0, 1]
        self.assertTrue(inner_core._tri_winding_ok_continuous(p0_q, p1_q, (0, 1, 2), cr0[0]))

    def test_coarse_lod_y_ceil_and_interior_overhead_leak_rejection(self) -> None:
        # Roof at lod=1 sits at y = 0.80, while coarse lod=4 roof sags to y = 0.60.
        secs, roles = _closed_sedan_sections()
        coarse_hood = _box_section("hood_lod4", (-0.75, 0.56, 0.65), (0.75, 0.60, 2.05), lod=4, subdiv=4)
        secs.append(coarse_hood)
        roles["hood_lod4"] = 4
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        occ_lod, occ4 = inner_core._lod_occ_tris(dmg, env, 4)
        self.assertEqual(occ_lod, 4)
        yc4 = inner_core._lod_y_ceil(env, occ_lod, occ4)
        # Coarse lod=4 ceiling must tighten from ~0.88 down to ~0.60!
        self.assertGreater(env.y_ceil.get(0.0, 1.35), 0.80)
        self.assertLessEqual(yc4.get(0.0, 1.35), 0.61)

        # Direct test of _drop_post_clamp_leaks catching an interior protrusion above a sloped
        # coarse occluder even when triangle vertices sit below the occluder!
        # Sloped roof occluder: flat peak at y=0.50 on x in [-0.5, 0.5], but dipped to y=0.40 at x=0
        # modeled by two front-facing (+Y) occluder tris forming a V-trough at x=0 (y=0.40) to x=+/-0.5 (y=0.50).
        occ_v = np.array(
            [
                [[-0.5, 0.50, -0.5], [-0.5, 0.50, 0.5], [0.0, 0.40, 0.5]],
                [[-0.5, 0.50, -0.5], [0.0, 0.40, 0.5], [0.0, 0.40, -0.5]],
                [[0.0, 0.40, -0.5], [0.0, 0.40, 0.5], [0.5, 0.50, 0.5]],
                [[0.0, 0.40, -0.5], [0.5, 0.50, 0.5], [0.5, 0.50, -0.5]],
            ],
            dtype=np.float64,
        )
        # Candidate triangle at y = 0.45 spanning x in [-0.4, +0.4]: vertices at x=+/-0.4 are BELOW
        # the roof (y_roof=0.48), while its centroid/interior at x=0 is 50 mm ABOVE y_roof=0.40!
        p0_q = np.array([[-0.4, 0.45, -0.2], [-0.4, 0.45, 0.2], [0.4, 0.45, 0.0]], dtype=np.float64)
        alive = [True]
        inner_core._drop_post_clamp_leaks(p0_q, [(0, 1, 2)], [0], alive, [False], occ_v)
        self.assertEqual(alive, [False])

    def test_half_step_vertex_cell_crossing_containment(self) -> None:
        # Reproduce a vertex that passes at f = 0.05 and f = 0.06 across a 0.05 m XZ cell boundary
        # while violating _crushed_shell_grids(..., 0.055) due to the bracket min(slice[5], slice[6]).
        secs, roles = _closed_sedan_sections()
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        dense = inner_core._dense_crushed_shells(dmg, None, env)
        # Construct a synthetic ceiling cliff at slice 6 in cell A while slice 5 is high and cell B is high.
        ix = int(math.floor((0.0 - dense.ox) / inner_core.GRID_CELL))
        iz_a = int(math.floor((1.20 - dense.oz) / inner_core.GRID_CELL))
        iz_b = iz_a + 1
        yc_mod = dense.y_ceil.copy()
        yc_mod[:, ix, iz_a] = 0.80
        yc_mod[:, ix, iz_b] = 0.80
        yc_mod[6:, ix, iz_a] = 0.50  # cliff drops 300 mm in cell A starting at slice 6
        dense_mod = inner_core._DenseCrushedGrids(
            dense.ox,
            dense.nx,
            dense.oy,
            dense.ny,
            dense.oz,
            dense.nz,
            yc_mod,
            dense.z_front_inner,
            dense.z_rear_inner,
            dense.x_side_pos,
            dense.x_side_neg,
        )
        # Vertex moves in +Z so at f=0.050 it's in cell A (z=z_edge-0.005), at f=0.055 still in cell A
        # (z=z_edge-0.001), and at f=0.060 crosses into cell B (z=z_edge+0.003). At y=0.65:
        # - slice[5][A] = 0.80 (OK), slice[6][B] = 0.80 (OK),
        # - bracket min(slice[5][A], slice[6][A]) at f=0.055 = 0.50 -> 150 mm violation!
        z_edge = dense.oz + (iz_a + 1) * inner_core.GRID_CELL
        z0 = z_edge - 0.045
        z1 = (
            z0 + 0.80
        )  # dz/df = 0.80 -> at 0.05: z_edge-0.005 (A); at 0.055: z_edge-0.001 (A); at 0.06: z_edge+0.003 (B)
        p0 = np.array([[0.0, 0.65, z0]], dtype=np.float64)
        p1 = np.array([[0.0, 0.65, z1]], dtype=np.float64)
        bp = np.zeros(1, dtype=bool)
        bn = np.zeros(1, dtype=bool)
        ok_before = inner_core._validate_quantized_verts_dense(env, dense_mod, p0, p1, bp, bn, [], 0.40, is_front=True)
        self.assertFalse(bool(ok_before[0]))
        p1_tight, changed = inner_core._tighten_p1_once_dense(
            env, dense_mod, p0, p1, bp, bn, inner_core._car_floor_lo(env), is_front=True
        )
        self.assertTrue(changed)
        # Because the 150 mm cliff at f=0.055 cannot be cleared without dropping p1 below y_floor_min,
        # the dense validator must still reject the vertex (so its triangle is dropped -> 0.00 mm violation).
        ok_after = inner_core._validate_quantized_verts_dense(
            env, dense_mod, p0, p1_tight, bp, bn, [], 0.40, is_front=True
        )
        self.assertFalse(bool(ok_after[0]))
        # With a reachable cliff at f=0.055 (0.648 vs 0.650), tightening pulls p1 down so it passes.
        yc_mod2 = dense.y_ceil.copy()
        yc_mod2[:, ix, iz_a] = 0.80
        yc_mod2[:, ix, iz_b] = 0.80
        yc_mod2[6:, ix, iz_a] = 0.648
        dense_mod2 = inner_core._DenseCrushedGrids(
            dense.ox,
            dense.nx,
            dense.oy,
            dense.ny,
            dense.oz,
            dense.nz,
            yc_mod2,
            dense.z_front_inner,
            dense.z_rear_inner,
            dense.x_side_pos,
            dense.x_side_neg,
        )
        p1_tight2, changed2 = inner_core._tighten_p1_once_dense(
            env, dense_mod2, p0, p1, bp, bn, inner_core._car_floor_lo(env), is_front=True
        )
        self.assertTrue(changed2)
        y_055 = float((1.0 - 0.055) * p0[0, 1] + 0.055 * p1_tight2[0, 1])
        self.assertLessEqual(y_055, 0.648 - inner_core.MARGIN_CRUSH + 1e-6)
        ok_after2 = inner_core._validate_quantized_verts_dense(
            env, dense_mod2, p0, p1_tight2, bp, bn, [], 0.40, is_front=True
        )
        self.assertTrue(bool(ok_after2[0]))

    def test_exact_curved_hood_3mm_interior_penetration_rejected(self) -> None:
        # Reproduce FER_F12_13 m8 (lod=4): a wide flat core triangle at y = 0.007944 m sits
        # below a curved/dipped intact hood mesh at all 3 vertices AND all 10 barycentric
        # probes, yet protrudes 3.34 mm above a small local dip (y_hood = 0.004609 m) inside
        # its interior (e.g. near barycentric (0.45, 0.12, 0.43), missed by sparse probes!).
        y_core = 0.007944
        y_dip = 0.004609  # 3.335 mm below y_core
        y_hi = 0.035  # surrounding hood sits well above y_core
        # Core triangle 0: flat at y_core covering (x in [0, 1], z in [0, 1]).
        # Core triangle 1: strictly below the hood everywhere (y = -0.05) above an upward-facing floor pan.
        p0_q = np.array(
            [
                [0.0, y_core, 0.0],
                [0.0, y_core, 1.0],
                [1.0, y_core, 0.0],
                [0.0, -0.05, 0.0],
                [0.0, -0.05, 1.0],
                [1.0, -0.05, 0.0],
            ],
            dtype=np.float64,
        )
        # Small localized dip centered at (x=0.36, z=0.44) — strictly between all 10 _DENSE_PROBES_W
        # points on tri 0 — surrounded by hood tris at y_hi, PLUS an upward-facing floor pan at y=-0.30.
        dx, dz, rad = 0.36, 0.44, 0.05
        ring = [
            (dx - rad, y_hi, dz - rad),
            (dx - rad, y_hi, dz + rad),
            (dx + rad, y_hi, dz + rad),
            (dx + rad, y_hi, dz - rad),
        ]
        ctr = (dx, y_dip, dz)
        # Outer hood canopy covering [-0.5, 1.5]^2 around the small square hole, plus 4 dipped fan tris
        hood_tris = [
            # 4 upward-facing (+Y) dipped fan tris inside [dx-rad, dx+rad] x [dz-rad, dz+rad]
            [ring[0], ring[1], ctr],
            [ring[1], ring[2], ctr],
            [ring[2], ring[3], ctr],
            [ring[3], ring[0], ctr],
            # 4 outer strips closing [-0.5, 1.5] x [-0.5, 1.5] at y = y_hi around the hole
            [(-0.5, y_hi, -0.5), (-0.5, y_hi, 1.5), (dx - rad, y_hi, 1.5)],
            [(-0.5, y_hi, -0.5), (dx - rad, y_hi, 1.5), (dx - rad, y_hi, -0.5)],
            [(dx + rad, y_hi, -0.5), (dx + rad, y_hi, 1.5), (1.5, y_hi, 1.5)],
            [(dx + rad, y_hi, -0.5), (1.5, y_hi, 1.5), (1.5, y_hi, -0.5)],
            [(dx - rad, y_hi, -0.5), (dx - rad, y_hi, dz - rad), (dx + rad, y_hi, dz - rad)],
            [(dx - rad, y_hi, -0.5), (dx + rad, y_hi, dz - rad), (dx + rad, y_hi, -0.5)],
            [(dx - rad, y_hi, dz + rad), (dx - rad, y_hi, 1.5), (dx + rad, y_hi, 1.5)],
            [(dx - rad, y_hi, dz + rad), (dx + rad, y_hi, 1.5), (dx + rad, y_hi, dz + rad)],
            # Upward-facing underbody floor pan at y = -0.30 (must NOT cause tri 1 at y=-0.05 to be dropped!)
            [(-0.5, -0.30, -0.5), (-0.5, -0.30, 1.5), (1.5, -0.30, 1.5)],
            [(-0.5, -0.30, -0.5), (1.5, -0.30, 1.5), (1.5, -0.30, -0.5)],
        ]
        # Enclose the 4 vertical sides with outward-facing (D3DCULL_CW) normals
        for a, b in (
            ((-0.5, -0.5), (-0.5, 1.5)),
            ((-0.5, 1.5), (1.5, 1.5)),
            ((1.5, 1.5), (1.5, -0.5)),
            ((1.5, -0.5), (-0.5, -0.5)),
        ):
            hood_tris.append([(a[0], -0.30, a[1]), (b[0], y_hi, b[1]), (a[0], y_hi, a[1])])
            hood_tris.append([(a[0], -0.30, a[1]), (b[0], -0.30, b[1]), (b[0], y_hi, b[1])])
        occ_tris = np.asarray(hood_tris, dtype=np.float64)
        # Verify sparse 10-probe overhead check alone misses tri 0's 3.34 mm interior penetration!
        tri0 = p0_q[np.array([[0, 1, 2]])]
        hits10 = inner_core._ray_visibility_hits(
            tri0, occ_tris, np.array([[0.0, 1.0, 0.0]], dtype=np.float64), dense_probes=True
        )
        self.assertEqual(float(hits10[0]), 0.0)

        # Exact _drop_post_clamp_leaks MUST drop penetrating tri 0 and keep safe tri 1 (native AND pure-Python)!
        from dsfforza import _accel

        bvh = _accel.body_sky_bvh_create(occ_tris[:, [0, 2, 1]])
        try:
            alive_native = [True, True]
            inner_core._drop_post_clamp_leaks(
                p0_q, [(0, 1, 2), (3, 4, 5)], [0, 1], alive_native, [False, False], occ_tris, bvh_occ=bvh
            )
            self.assertEqual(alive_native, [False, True])
        finally:
            if bvh is not None:
                bvh.close()
        alive_py = [True, True]
        inner_core._drop_post_clamp_leaks(
            p0_q, [(0, 1, 2), (3, 4, 5)], [0, 1], alive_py, [False, False], occ_tris, bvh_occ=None
        )
        self.assertEqual(alive_py, [False, True])

        # Partially occluded penetration blind-spot regression: place an upward-facing 5 x 5 mm
        # micro-occluder centered at (0.36, 0.018, 0.44) directly over the max-penetration vertex
        # while the surrounding positive-penetration region P_+ stays exposed. BOTH native and
        # pure-Python paths MUST still reject penetrating tri 0 while keeping safe recessed tri 1.
        h = 0.0025
        y_cap = 0.018
        micro_cap = np.array(
            [
                [(dx - h, y_cap, dz - h), (dx - h, y_cap, dz + h), (dx + h, y_cap, dz + h)],
                [(dx - h, y_cap, dz - h), (dx + h, y_cap, dz + h), (dx + h, y_cap, dz - h)],
            ],
            dtype=np.float64,
        )
        occ_partial = np.concatenate((occ_tris, micro_cap), axis=0)
        bvh_p = _accel.body_sky_bvh_create(occ_partial[:, [0, 2, 1]])
        try:
            alive_p_nat = [True, True]
            inner_core._drop_post_clamp_leaks(
                p0_q, [(0, 1, 2), (3, 4, 5)], [0, 1], alive_p_nat, [False, False], occ_partial, bvh_occ=bvh_p
            )
            self.assertEqual(alive_p_nat, [False, True])
        finally:
            if bvh_p is not None:
                bvh_p.close()
        alive_p_py = [True, True]
        inner_core._drop_post_clamp_leaks(
            p0_q, [(0, 1, 2), (3, 4, 5)], [0, 1], alive_p_py, [False, False], occ_partial, bvh_occ=None
        )
        self.assertEqual(alive_p_py, [False, True])

    def test_inboard_wheelwell_rails_excluded_from_x_side_only_for_enclosed_wheels(self) -> None:
        # Enclosed sedan with an inboard role-37 frame rail inside the front wheel-arch cavity
        # (x = 0.50 < |hx| - hw = 0.64, z in [1.10, 1.60], y in [0.15, 0.65]).
        secs, roles = _closed_sedan_sections()
        secs.append(_box_section("inboard_rail", (0.42, 0.18, 1.12), (0.52, 0.62, 1.58), subdiv=3))
        roles["inboard_rail"] = 37
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        self.assertTrue(env.enclosed[0][0])
        w0 = env.wheels[0]
        _, yc0 = env.enclosed[0]
        r_well = inner_core._wheel_arch_radius(w0, yc0)
        # Direct mask checks:
        # 0: role 37 inside circular opening & inboard of tyre inner face (0.64) -> masked (True)
        # 1: role 37 exterior fender skin at x = 0.95 -> NOT masked (False)
        # 2: role 37 far ahead of wheel at z = 2.15 -> NOT masked (False)
        # 3: role 37 inside bounding rectangle (y=y_crown, z=hz+r_well) but OUTSIDE circle -> NOT masked (False)
        # 4: exterior panel role 4 (hood) / 35 (bumper) / 33 (fender) inside circle -> NOT masked (False)
        pts = np.array(
            [
                [0.52, w0.hy, w0.hz],
                [0.95, w0.hy, w0.hz],
                [0.52, w0.hy, 2.15],
                [0.52, yc0, w0.hz + r_well],
                [0.52, w0.hy, w0.hz],
                [0.52, w0.hy, w0.hz],
                [0.52, w0.hy, w0.hz],
            ],
            dtype=np.float64,
        )
        pt_roles = np.array([37, 37, 37, 37, 4, 35, 33], dtype=np.int32)
        masked = inner_core._inboard_wheelwell_side_mask(pts, pt_roles, env.wheels, env.enclosed, +1.0)
        self.assertEqual(masked.tolist(), [True, False, False, False, False, False, False])
        # x_side_pos at the wheel center stays on the exterior body skin (~0.95), never snapping to 0.52.
        xp = env.x_side_pos.get(0.34, 1.35)
        self.assertTrue(math.isfinite(xp))
        self.assertGreater(xp, 0.90)
        # Open-wheel car (enclosed == False): inboard fuselage is NEVER excluded!
        enc_open = {wi: (False, yc) for wi, (_, yc) in env.enclosed.items()}
        masked_open = inner_core._inboard_wheelwell_side_mask(pts, pt_roles, env.wheels, enc_open, +1.0)
        self.assertEqual(masked_open.tolist(), [False] * len(pts))

    def test_height_split_front_firewall_and_rear_arch_crush_bound(self) -> None:
        # Windscreen sits at y in [0.78, 1.35], z in [0.25, 0.95] (ws_hi_z = 0.95),
        # while cabin interior ends at z = 0.55 plus a small forward footwell/pedal box
        # (< 2% of interior verts) at z = 0.68 -> footwell_front_z = 0.68 -> z_front_firewall = 0.70.
        secs, roles = _closed_sedan_sections()
        secs = [s for s in secs if s.name not in ("glassF", "interior")] + [
            _box_section("glassF", (-0.75, 0.78, 0.25), (0.75, 1.35, 0.95), material="window", subdiv=2),
            _box_section("interior", (-0.70, 0.25, -0.85), (0.70, 1.15, 0.55), material="interior", subdiv=6),
            _box_section("interior", (0.15, 0.25, 0.56), (0.40, 0.45, 0.68), material="interior", subdiv=1),
        ]
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes())
        env = inner_core.build_core_envelope(dmg, with_vista=False)
        self.assertIsNotNone(env)
        assert env is not None
        self.assertIsNotNone(env.ws_lo_y)
        assert env.ws_lo_y is not None
        self.assertAlmostEqual(env.ws_lo_y, 0.78, places=3)
        self.assertAlmostEqual(env.z_front_firewall_cowl, 0.95, places=3)
        # Real footwell bound prevents cutting through the pedal box at z = 0.68 (unlike global p98 ~ 0.55).
        self.assertLess(env.interior_front_z, 0.60)
        self.assertGreaterEqual(env.z_front_firewall, 0.68 + inner_core.MARGIN_FIREWALL - 1e-4)
        self.assertLess(env.z_front_firewall, env.z_front_firewall_cowl - 0.20)

        # Front core extends rearward to z_front_firewall (~0.70) below windscreen bottom,
        # while every vertex with z < z_front_firewall_cowl stays strictly <= ws_lo_y - MARGIN_TOP.
        front = inner_core._build_front_core(env, fine=True)
        pos = np.asarray(front.pos, dtype=np.float64)
        behind_cowl = pos[:, 2] < env.z_front_firewall_cowl - 1e-4
        self.assertTrue(bool(behind_cowl.any()))
        self.assertLessEqual(float(pos[behind_cowl, 1].max()), env.ws_lo_y - inner_core.MARGIN_TOP + 1e-6)
        self.assertGreaterEqual(float(pos[:, 2].min()), 0.68 + inner_core.MARGIN_FIREWALL - 1e-4)

        # Front wheel well (including outer arch cap) also never exceeds ws_lo_y - MARGIN_TOP behind z_cowl.
        ww = inner_core._build_wheel_well(env, 0, fine=True)
        if ww.pos:
            ww_p = np.asarray(ww.pos, dtype=np.float64)
            ww_behind = ww_p[:, 2] < env.z_front_firewall_cowl - 1e-4
            if ww_behind.any():
                self.assertLessEqual(float(ww_p[ww_behind, 1].max()), env.ws_lo_y - inner_core.MARGIN_TOP + 1e-6)

        # Dense validator allows a rear wheel-arch vertex below windscreen at z = 0.85 (< z_cowl = 0.95,
        # > z_low = 0.70) crushing to z = 0.74, and also enforces min(p0.z, z_fw_eff) so a vertex
        # at y = 0.82 (>= ws_lo_y - MARGIN_TOP, < y_ceil) that starts at z = 0.85 and stays there survives.
        dense = inner_core._dense_crushed_shells(dmg, None, env)
        p0_test = np.array([[0.20, 0.40, 0.85], [0.20, 0.82, 0.85]], dtype=np.float64)
        p1_test = np.array([[0.20, 0.40, 0.74], [0.20, 0.82, 0.85]], dtype=np.float64)
        bp = np.zeros(2, dtype=bool)
        bn = np.zeros(2, dtype=bool)
        ok = inner_core._validate_quantized_verts_dense(env, dense, p0_test, p1_test, bp, bn, [], 0.40, is_front=True)
        self.assertEqual(ok.tolist(), [True, True])
        # Vertex above windscreen starting ahead of z_cowl (z=1.00) crushing behind z_cowl (z=0.80) is rejected!
        p0_hi = np.array([[0.20, 0.82, 1.00]], dtype=np.float64)
        p1_hi = np.array([[0.20, 0.82, 0.80]], dtype=np.float64)
        ok_hi = inner_core._validate_quantized_verts_dense(
            env, dense, p0_hi, p1_hi, np.zeros(1, dtype=bool), np.zeros(1, dtype=bool), [], 0.40, is_front=True
        )
        self.assertEqual(ok_hi.tolist(), [False])
        # Upward-buckling vertex starting below ws_lo_y (y=0.65, z=1.00) buckling up to y=0.82 (>= ws_lo_y - MARGIN_TOP)
        # must be clamped at z_front_firewall_cowl (0.95), never behind z_cowl!
        sh1 = inner_core._crushed_shell_grids(dmg, None, env, 1.0)
        p0_up = np.array([[0.20, 0.65, 1.00]], dtype=np.float64)
        p1_up = np.array([[0.20, 0.82, 0.75]], dtype=np.float64)
        clamped_up = inner_core._clamp_points_to_shell(p1_up, sh1, env, is_front=True, p0_ref=p0_up)
        self.assertGreaterEqual(float(clamped_up[0, 2]), env.z_front_firewall_cowl - 1e-4)

    def test_side_aprons_not_capped_at_bay_y_and_floor_spike_fallback(self) -> None:
        # Place a low Forzavista engine block (y in [0.30, 0.70]) inside a tall bay (y_ceil = 0.92).
        secs, roles = _closed_sedan_sections()
        v12_sec = _box_section("v12", (-0.55, 0.30, 1.00), (0.55, 0.70, 1.90), subdiv=3)
        sub = v12_sec.subsections[0]
        raw_p = carbin.pool_arrays(v12_sec.vertices_for(sub))[0]
        fv_draw = SimpleNamespace(assembly="engine", positions=raw_p, indices=sub.tri_array().ravel())
        dmg = _make_synthetic_plan(secs, roles, wheels=_standard_wheel_boxes(), forzavista=[fv_draw])
        env = inner_core.build_core_envelope(dmg, with_vista=True)
        self.assertIsNotNone(env)
        assert env is not None

        front = inner_core._build_front_core(env, fine=True)
        pos = np.asarray(front.pos, dtype=np.float64)
        nrm = np.asarray(front.nrm, dtype=np.float64)
        tris = np.asarray(front.tris, dtype=np.int64)
        # Vertical ±X side aprons reach well above bay_y - MARGIN_BAY_FLOOR (0.285 m) up toward y_top (~0.89).
        apron_ys = [pos[v, 1] for a, b, c in tris.tolist() if abs(nrm[a, 0]) > 0.9 for v in (a, b, c)]
        self.assertTrue(apron_ys)
        self.assertGreater(max(apron_ys), 0.75)
        # Every inward-facing side apron triangle (facing toward x = 0) is coupled to its outward twin
        # via underbody_of so an orphaned inward apron never survives after intact visibility culling.
        inward_aprons = [
            ti
            for ti, (a, b, c) in enumerate(front.tris)
            if abs(nrm[a, 0]) > 0.9 and float(nrm[a, 0]) * float(pos[[a, b, c], 0].mean()) < -1e-4
        ]
        self.assertTrue(inward_aprons)
        for ti in inward_aprons:
            self.assertIn(ti, front.underbody_of)

        # Horizontal +Y deck overlapping the engine still stays strictly below bay_y - MARGIN_BAY_FLOOR (0.285 m).
        for a, b, c in tris.tolist():
            if nrm[a, 1] <= 0.5:
                continue
            pts_t = pos[[a, b, c]]
            if (
                pts_t[:, 0].max() > -0.50
                and pts_t[:, 0].min() < 0.50
                and pts_t[:, 2].max() > 1.05
                and pts_t[:, 2].min() < 1.85
            ):
                self.assertLessEqual(float(pts_t[:, 1].max()), 0.30 - inner_core.MARGIN_BAY_FLOOR + 1e-4)

        # High-clearance chassis (e.g. Warthog): finite local y_floor > hub_y is ALWAYS respected
        # (never dragged down to a low center axle or hub_y).
        car_lo = inner_core._car_floor_lo(env)
        hub_y = env.wheels[0].hy
        ix_w, iz_w = env.y_floor.idx(0.61, 1.35)
        ix_0, _ = env.y_floor.idx(0.0, 1.35)
        env.y_floor.data[ix_0, iz_w] = hub_y - 0.15  # low center differential/axle
        env.y_floor.data[ix_w, iz_w] = hub_y + 0.30  # real high chassis floor at xin
        y_high = inner_core._floor_y_at_well(env, 0.61, 1.35, hub_y, car_lo)
        self.assertAlmostEqual(y_high, hub_y + 0.30 + inner_core.MARGIN_BOT, places=4)
        # Missing cell (inf) at xin falls back to the real inboard floor at z.
        env.y_floor.data[ix_w, iz_w] = math.inf
        y_inf = inner_core._floor_y_at_well(env, 0.61, 1.35, hub_y, car_lo)
        self.assertLessEqual(y_inf, hub_y + 1e-6)
        self.assertGreaterEqual(y_inf, car_lo - 1e-6)
        # All cells missing across [0..xin] falls back to max(car_lo, hub_y).
        lo_i, hi_i = min(ix_0, ix_w), max(ix_0, ix_w)
        env.y_floor.data[lo_i : hi_i + 1, iz_w] = math.inf
        y_all_inf = inner_core._floor_y_at_well(env, 0.61, 1.35, hub_y, car_lo)
        self.assertAlmostEqual(y_all_inf, max(car_lo, hub_y), places=4)


if __name__ == "__main__":
    unittest.main()
