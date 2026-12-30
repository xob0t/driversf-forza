"""Unit tests for Car-Damage P1 #5 crush geometry, seams, front-structure split, and UV1 upgrades.

uv run python -m tests test_damage_crush_upgrade
"""

from __future__ import annotations

import math
import unittest

import numpy as np

from dsfforza.convert.damage import mesh_fields as MF
from dsfforza.convert.damage import plan_fields as PF
from dsfforza.convert.damage.core import POSITION_UNITS, SEAM_STILL, Box
from dsfforza.convert.damage.host import Panel
from dsfforza.convert.damage.seams import HOST_FREE_BORDER_MOTION, _SeamsMixin

STD_BOX = Box((-0.95, 0.0, -2.25), (0.95, 1.40, 2.25))  # W=1.90, H=1.40, L=4.50


class TestWheelCylinderClamp(unittest.TestCase):
    def test_front_bodywork_stops_at_tyre_tread_and_never_penetrates(self) -> None:
        # Front-left wheel (role 27) at (+0.78, 0.34, 1.35), radius=0.34, width=0.26 (hw=0.13).
        hub = (0.78, 0.34, 1.35)
        rad, hw = 0.34, 0.13
        pboxes = {
            MF.BONNET_ROLE: Box((-0.75, 0.70, 0.75), (0.75, 0.90, 2.15)),
            27: Box((hub[0] - hw, hub[1] - rad, hub[2] - rad), (hub[0] + hw, hub[1] + rad, hub[2] + rad)),
        }
        # Front bumper vertices directly ahead of the wheel tyre at hub height and slightly above.
        pos = np.array(
            [
                [0.78, 0.34, 1.80],  # 35 directly ahead of tyre centreline (11 cm ahead of tread 1.69)
                [0.78, 0.50, 1.75],  # 35 upper ahead of tyre
                [0.00, 0.34, 2.25],  # 35 car centreline (outside wheel X-slab -> unclamped)
                [0.78, 0.90, 1.35],  # 33 above top of tyre (y=0.90 > 0.68 -> unclamped)
            ]
        )
        roles = np.array([35, 35, 35, 33], dtype=np.int32)
        s12_raw, _ = MF.synthesize_crush(
            pos, None, roles, STD_BOX, panel_boxes={MF.BONNET_ROLE: pboxes[MF.BONNET_ROLE]}
        )
        # Without clamp, vertex 0 crushes into the tyre (z < 1.69).
        self.assertLess(float(s12_raw[0, 2]), hub[2] + rad - 0.05)

        s12_clamped, _ = MF.synthesize_crush(pos, None, roles, STD_BOX, panel_boxes=pboxes)
        # Vertices 0 and 1 must stay outside the tyre cylinder (r >= rad).
        for idx in (0, 1):
            r1 = math.hypot(float(s12_clamped[idx, 1]) - hub[1], float(s12_clamped[idx, 2]) - hub[2])
            self.assertGreaterEqual(r1, rad - 1e-9)
        # Vertex 2 (centreline) and vertex 3 (above tyre) are completely unaffected.
        np.testing.assert_allclose(s12_clamped[2], s12_raw[2], atol=1e-12)
        np.testing.assert_allclose(s12_clamped[3], s12_raw[3], atol=1e-12)

    def test_chord_jump_and_sidewall_and_exempt_roles(self) -> None:
        hub = (0.78, 0.34, 1.35)
        rad, hw = 0.34, 0.13
        cyls = [(hub[0], hub[1], hub[2], rad, hw)]
        # 0: chord jump across axle plane hz near top of tyre (z0=+1.48 -> z1=+1.20 with |y-hy|=0.30 < rad)
        # 1: sidewall approach from outside X-slab (x0=0.95 -> x1=0.80, r0=0.05 < rad)
        # 2: vertex already inside tyre at p0 -> must remain completely unchanged (zero intact distortion)
        # 3: suspension role 188 inside tyre -> exempt from clamping
        # 4: front hub role 155 -> exempt from clamping
        pos = np.array(
            [
                [0.78, 0.64, 1.55],
                [0.95, 0.34, 1.35],
                [0.78, 0.34, 1.35],
                [0.78, 0.34, 1.35],
                [0.78, 0.34, 1.35],
            ]
        )
        s12_in = np.array(
            [
                [0.78, 0.64, 1.15],
                [0.80, 0.34, 1.35],
                [0.78, 0.34, 1.25],
                [0.78, 0.44, 1.35],
                [0.78, 0.34, 1.20],
            ]
        )
        roles = np.array([35, 31, 38, 188, 155], dtype=np.int32)
        out = MF._clamp_to_wheel_cylinders(pos, s12_in, roles, cyls)
        # 0 stopped on front tread surface (z >= hz + sqrt(rad^2 - 0.30^2))
        z_expected = hub[2] + math.sqrt(rad * rad - 0.30 * 0.30)
        self.assertAlmostEqual(float(out[0, 2]), z_expected, places=9)
        # 1 stopped on outer sidewall x = hx + hw
        self.assertAlmostEqual(float(out[1, 0]), hub[0] + hw, places=9)
        # 2 (already inside at p0), 3 (suspension), 4 (hub) untouched
        np.testing.assert_allclose(out[2], s12_in[2], atol=1e-12)
        np.testing.assert_allclose(out[3], s12_in[3], atol=1e-12)
        np.testing.assert_allclose(out[4], s12_in[4], atol=1e-12)


class TestBumperCheekTaperAndDoorDentAndBootTilt(unittest.TestCase):
    def test_bumper_cheek_x_taper_front_and_rear(self) -> None:
        pboxes = {MF.BONNET_ROLE: Box((-0.75, 0.70, 0.85), (0.75, 0.90, 2.20))}
        pos = np.array(
            [
                [0.00, 0.30, 2.25],  # 35 centre
                [0.475, 0.30, 2.25],  # 35 mid (xf=0.5)
                [0.95, 0.30, 2.15],  # 35 outer cheek (xf=1.0)
                [-0.95, 0.30, 2.15],  # 35 opposite cheek (xf=1.0)
                [0.00, 0.30, -2.25],  # 36 centre
                [0.95, 0.30, -2.15],  # 36 outer cheek (xf=1.0)
            ]
        )
        roles = np.array([35, 35, 35, 35, 36, 36], dtype=np.int32)
        s12, _ = MF.synthesize_crush(pos, None, roles, STD_BOX, panel_boxes=pboxes)
        dz = s12[:, 2] - pos[:, 2]
        # Front: strictly monotonic taper from centre to cheek, symmetric left/right.
        self.assertLess(dz[0], dz[1])
        self.assertLess(dz[1], dz[2])
        self.assertAlmostEqual(float(dz[2]), float(dz[3]), places=12)
        # Rear: centre pushes forward significantly more than outer cheek.
        self.assertGreater(dz[4], 0.10)
        self.assertGreater(dz[4], dz[5] * 5.0)

    def test_door_inward_denting_and_zero_boundaries(self) -> None:
        door_l = Box((0.88, 0.15, -0.40), (0.95, 1.30, 0.80))
        door_r = Box((-0.95, 0.15, -0.40), (-0.88, 1.30, 0.80))
        pboxes = {31: door_l, 32: door_r}
        y_waist = STD_BOX.lo[1] + MF.WAIST_Y_REL * STD_BOX.size[1]  # 0.91
        y_mid = 0.5 * (0.15 + y_waist)  # 0.53
        z_mid = 0.5 * (-0.40 + 0.80)  # 0.20
        pos = np.array(
            [
                [0.95, y_mid, 0.80],  # 0: front hinge edge (zf=1) -> 0
                [0.95, y_mid, -0.40],  # 1: rear jamb edge (zf=0) -> 0
                [0.95, 0.15, z_mid],  # 2: bottom sill edge (yf=0) -> 0
                [0.95, y_waist, z_mid],  # 3: beltline (yf=1) -> 0
                [0.95, 1.25, z_mid],  # 4: upper window frame (y > y_waist) -> 0
                [0.95, y_mid, z_mid],  # 5: left door belly -> inward (-x)
                [-0.95, y_mid, z_mid],  # 6: right door belly -> inward (+x)
            ]
        )
        roles = np.array([31, 31, 31, 31, 31, 31, 32], dtype=np.int32)
        s12, _ = MF.synthesize_crush(pos, None, roles, STD_BOX, panel_boxes=pboxes)
        d = s12 - pos
        for edge_i in range(5):
            np.testing.assert_allclose(d[edge_i], [0.0, 0.0, 0.0], atol=1e-12)
        expected = MF.DEFAULT_CRUSH_PARAMS.door_x * STD_BOX.size[0]
        self.assertAlmostEqual(float(d[5, 0]), -expected, places=9)
        self.assertAlmostEqual(float(d[6, 0]), +expected, places=9)
        self.assertGreater(expected, 0.020)

    def test_boot_vertical_tailgate_suppresses_upward_overshoot(self) -> None:
        # Tall van / armored SUV (H=2.40, L=5.60) with a vertical rear tailgate (bl=0.12, bh=1.20).
        van_box = Box((-1.05, 0.0, -2.80), (1.05, 2.40, 2.80))
        tailgate_box = Box((-0.90, 0.40, -2.80), (0.90, 1.60, -2.68))
        pos = np.array([[0.0, 1.60, -2.68], [0.0, 0.40, -2.80]])
        roles = np.array([5, 5], dtype=np.int32)
        s12, _ = MF.synthesize_crush(pos, None, roles, van_box, panel_boxes={5: tailgate_box})
        d = s12 - pos
        np.testing.assert_allclose(d[0], [0.0, 0.0, 0.0], atol=1e-12)
        # Vertical tailgate must NOT overshoot 96-115 mm upward (cos_tilt = 0.12 / hypot(0.12, 1.20) ~ 0.10).
        self.assertLess(float(d[1, 1]), 0.020)
        # Forward longitudinal crush boot_z still applies cleanly.
        self.assertGreater(float(d[1, 2]), 0.10)


class TestHostFreeSeamsAndRole37AndRole38Uv1(unittest.TestCase):
    def test_host_free_border_motion_frees_wing_front_struct_and_keeps_still_seams_pinned(self) -> None:
        class _DummyPlan(_SeamsMixin):
            def __init__(self) -> None:
                self._host_free_mesh = True
                self.report: dict = {}
                self.panels = {
                    (0, 0): Panel(pair=(0, 0), records=[], part=1, role=38),
                    (0, 1): Panel(pair=(0, 1), records=[], part=2, role=37),
                    (2, 2): Panel(pair=(2, 2), records=[], part=3, role=33),
                    (3, 3): Panel(pair=(3, 3), records=[], part=4, role=34),
                    (4, 4): Panel(pair=(4, 4), records=[], part=5, role=31),
                    (5, 5): Panel(pair=(5, 5), records=[], part=6, role=54),
                    (6, 6): Panel(pair=(6, 6), records=[], part=7, role=55),
                }
                self._seam = {
                    (100, 100, 100): ((0, 1), (2, 2)),  # 37|33 trim seam -> FREE
                    (200, 100, 100): ((0, 1), (2, 2)),  # 37|33 paint seam -> STILL PINNED
                    (300, 100, 100): ((0, 0), (0, 1)),  # 38|37 trim seam -> PINNED
                    (400, 100, 100): ((0, 0), (4, 4)),  # 38|31 trim seam -> PINNED
                }
                self._seam_paint = {(200, 100, 100)}

        plan = _DummyPlan()
        motion = plan._border_motion(None)  # type: ignore[arg-type]
        self.assertIs(motion, HOST_FREE_BORDER_MOTION)
        self.assertGreater(motion[frozenset((33, 37))], SEAM_STILL)
        self.assertGreater(motion[frozenset((34, 37))], SEAM_STILL)
        self.assertGreater(motion[frozenset((54, 55))], SEAM_STILL)
        self.assertFalse(plan._pinned((0, 1), (2, 2), motion))
        self.assertFalse(plan._pinned((0, 1), (3, 3), motion))
        self.assertFalse(plan._pinned((5, 5), (6, 6), motion))
        self.assertTrue(plan._pinned((0, 0), (0, 1), motion))
        self.assertTrue(plan._pinned((0, 0), (4, 4), motion))
        self.assertTrue(plan._pinned((2, 2), (4, 4), motion))

        pin_near = plan._pin_map(None)  # type: ignore[arg-type]
        # Only 3 of the 4 seams are pinned (trim 37|33 is free; paint 37|33, 38|37, 38|31 stay pinned).
        self.assertEqual(plan.report["pinned_seam_positions"], [3])
        # Wing (2,2) has only the paint seam (200/4096) pinned, not the trim seam (100/4096).
        wing_pts = pin_near[(2, 2)][0]
        self.assertEqual(len(wing_pts), 1)
        self.assertAlmostEqual(float(wing_pts[0, 0]), 200.0 / POSITION_UNITS, places=6)

    def test_plan_fields_splits_front_structure_from_chassis_triangles(self) -> None:
        class _DummyLayout:
            def __init__(self) -> None:
                self.body_box = STD_BOX
                self.panels = {
                    4: Box((-0.75, 0.70, 0.90), (0.75, 0.90, 2.20)),
                    37: Box((-0.95, 0.0, 0.90), (0.95, 0.90, 2.25)),
                    38: STD_BOX,
                }
                self.windscreen = (Box((-0.70, 0.90, 0.30), (0.70, 1.35, 0.90)), (0.0, 1.1, 0.6), (0.0, 0.0, 0.0, 1.0))
                self.panel_tris = {
                    38: np.array(
                        [
                            # 0: front nose low -> role 37
                            [[0.0, 0.30, 2.10], [0.2, 0.30, 2.10], [0.1, 0.50, 2.10]],
                            # 1: front inner bay low -> role 37
                            [[0.0, 0.40, 1.50], [0.2, 0.40, 1.50], [0.1, 0.60, 1.50]],
                            # 2: cabin roof -> role 38
                            [[0.0, 1.35, 0.00], [0.2, 1.35, 0.00], [0.1, 1.35, 0.20]],
                            # 3: rear quarter -> role 38
                            [[0.9, 0.40, -1.80], [0.9, 0.40, -1.50], [0.9, 0.70, -1.65]],
                        ],
                        dtype=np.float64,
                    )
                }
                self.panel_tris_paint = {38: np.array([True, False, True, True], dtype=bool)}

        split = PF._split_front_structure_tris(_DummyLayout())
        self.assertIsNotNone(split)
        assert split is not None
        t37, p37, t38, p38 = split
        self.assertEqual(len(t37), 2)
        self.assertEqual(len(t38), 2)
        np.testing.assert_array_equal(p37, [True, False])
        np.testing.assert_array_equal(p38, [True, True])

    def test_role38_and_role37_front_rear_uv1_projection_and_triangle_seam_split(self) -> None:
        pos = np.array(
            [
                [0.0, 0.30, -2.20],  # 0: role 38 low rear valance -> rear bumper scratch tile
                [0.4, 0.50, -2.10],  # 1: role 38 low rear corner -> rear bumper scratch tile
                [0.0, 1.10, -2.10],  # 2: role 38 upper rear above waist -> clean
                [0.0, 0.30, 0.00],  # 3: role 38 mid-car bulkhead facing rear -> clean
                [0.0, 0.30, 2.20],  # 4: role 38 low front nose -> front bumper scratch tile
                [0.0, 0.30, 2.20],  # 5: role 37 low front nose -> front bumper scratch tile
                [0.9, 0.30, 1.60],  # 6: role 37 low left flank -> left side strip
            ]
        )
        nrm = np.array(
            [
                [0.0, 0.0, -1.0],
                [0.2, 0.0, -0.98],
                [0.0, 0.0, -1.0],
                [0.0, 0.0, -1.0],
                [0.0, 0.0, 1.0],
                [0.0, 0.0, 1.0],
                [1.0, 0.0, 0.0],
            ]
        )
        roles = np.array([38, 38, 38, 38, 38, 37, 37], dtype=np.int32)
        uv = MF.synthesize_decal_uv1(pos, nrm, roles, STD_BOX)
        self.assertEqual(int(MF.in_lamp_shatter_tile(uv).sum()), 0)
        # 0 & 1 on rear bumper tile
        for idx in (0, 1):
            self.assertGreaterEqual(uv[idx, 0], MF.CHASSIS_REAR_U[0] - 1e-9)
            self.assertLessEqual(uv[idx, 0], MF.CHASSIS_REAR_U[1] + 1e-9)
            self.assertGreaterEqual(uv[idx, 1], MF.CHASSIS_REAR_V[0] - 1e-9)
            self.assertLessEqual(uv[idx, 1], MF.CHASSIS_REAR_V[1] + 1e-9)
        # 2 (above waist) and 3 (mid-car) stay clean
        np.testing.assert_allclose(uv[2], MF.DECAL_CLEAN_UV1, atol=1e-9)
        np.testing.assert_allclose(uv[3], MF.DECAL_CLEAN_UV1, atol=1e-9)
        # 4 & 5 on front bumper tile
        for idx in (4, 5):
            self.assertGreaterEqual(uv[idx, 0], MF.CHASSIS_FRONT_U[0] - 1e-9)
            self.assertLessEqual(uv[idx, 0], MF.CHASSIS_FRONT_U[1] + 1e-9)
            self.assertGreaterEqual(uv[idx, 1], MF.CHASSIS_FRONT_V[0] - 1e-9)
            self.assertLessEqual(uv[idx, 1], MF.CHASSIS_FRONT_V[1] + 1e-9)
        # 6 (role 37 left side) on left side strip
        self.assertGreaterEqual(uv[6, 1], MF.CHASSIS_SIDE_V_LEFT[0] - 1e-9)
        self.assertLessEqual(uv[6, 1], MF.CHASSIS_SIDE_V_LEFT[1] + 1e-9)

        # Triangle seam split between rear-facing corner (-z) and left side flank (+x) on role 38.
        c_pos = np.array(
            [
                [0.95, 0.20, -2.20],  # 0 shared rear-left bottom corner
                [0.95, 0.70, -2.20],  # 1 shared rear-left top corner
                [0.95, 0.20, -1.50],  # 2 side flank bottom
                [0.40, 0.20, -2.20],  # 3 rear valance bottom
            ]
        )
        c_roles = np.full(4, 38, dtype=np.int32)
        # Tri 0: +x outward normal (0, 1, 2 -> (0,0.5,0) x (0,0,0.7) = (+0.35, 0, 0)) -> CHASSIS_LEFT
        # Tri 1: -z outward normal (0, 3, 1 -> (-0.55,0,0) x (0,0.5,0) = (0, 0, -0.275)) -> CHASSIS_REAR
        c_tris = np.array([[0, 1, 2], [0, 3, 1]], dtype=np.int64)
        res = MF.synthesize_decal_uv1_triangles(c_pos, None, c_roles, c_tris, STD_BOX)
        all_uv = np.vstack([res.uv1, res.split_uv1])
        self.assertEqual(len(res.split_src), 2)
        self.assertEqual(int(MF.in_lamp_shatter_tile(all_uv).sum()), 0)
        tri_uv = all_uv[res.tris]
        # Tri 0 stays strictly inside left side strip; Tri 1 stays strictly inside rear bumper tile.
        self.assertTrue((tri_uv[0, :, 1] >= MF.CHASSIS_SIDE_V_LEFT[0] - 1e-9).all())
        self.assertTrue((tri_uv[1, :, 1] <= MF.CHASSIS_REAR_V[1] + 1e-9).all())


if __name__ == "__main__":
    unittest.main()
