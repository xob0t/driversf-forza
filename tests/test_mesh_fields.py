"""Unit and strict held-out LOO parity tests for host-free crush (s12) and planar UV1
synthesizers (`src/dsfforza/convert/damage/mesh_fields.py`, Part of #903).

    uv run python -m tests mesh_fields
"""

from __future__ import annotations

import math
import unittest

import numpy as np

from dsfforza import REPO
from dsfforza.convert.damage import mesh_fields as MF
from dsfforza.convert.damage.core import Box

VANILLA_SP = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
STD_BOX = Box((-0.95, 0.0, -2.25), (0.95, 1.40, 2.25))  # W=1.90, H=1.40, L=4.50


def _synthetic_car(
    spool_id: int,
    model: str,
    size: tuple[float, float, float],
    params: MF.CrushParams,
    *,
    scale_override: float = 1.0,
) -> MF.VanillaCarSample:
    """Build a synthetic multi-role vehicle whose ground-truth `disp` follows `params`."""
    w, h, length = size
    lo = (-w / 2.0, 0.0, -length / 2.0)
    hi = (w / 2.0, h, length / 2.0)
    box = Box(lo, hi)

    pts: list[tuple[float, float, float]] = []
    nrms: list[tuple[float, float, float]] = []
    roles: list[int] = []
    lit: list[bool] = []

    def add(role: int, xs, ys, zs, nrm=(0.0, 1.0, 0.0), *, is_lit: bool = False) -> None:
        for x, y, z in zip(xs, ys, zs, strict=True):
            pts.append((float(x), float(y), float(z)))
            nrms.append(nrm)
            roles.append(role)
            lit.append(is_lit)

    # Front bumper (35), front structure (37), rear bumper (36), headlights (50/51)
    t = np.linspace(-0.4, 0.4, 12)
    add(35, t * w, np.full_like(t, 0.25 * h), np.full_like(t, 0.5 * length), (0.0, 0.0, 1.0))
    add(37, t * w, np.full_like(t, 0.35 * h), np.linspace(0.2, 0.48, 12) * length, (0.0, 0.0, 1.0))
    add(36, t * w, np.full_like(t, 0.25 * h), np.full_like(t, -0.5 * length), (0.0, 0.0, -1.0))
    add(
        50,
        np.linspace(0.25, 0.45, 6) * w,
        np.full(6, 0.45 * h),
        np.full(6, 0.48 * length),
        (0.0, 0.0, 1.0),
        is_lit=True,
    )
    add(
        51,
        np.linspace(-0.45, -0.25, 6) * w,
        np.full(6, 0.45 * h),
        np.full(6, 0.48 * length),
        (0.0, 0.0, 1.0),
        is_lit=True,
    )

    # Bonnet (4), boot (5), front wings (33/34), doors (31/32), chassis (38), glass (8), suspension (188/190)
    zb = np.linspace(0.10, 0.48, 15) * length
    add(4, np.linspace(-0.35, 0.35, 15) * w, np.full_like(zb, 0.62 * h), zb, (0.0, 1.0, 0.0))
    zr = np.linspace(-0.48, -0.20, 15) * length
    add(5, np.linspace(-0.35, 0.35, 15) * w, np.full_like(zr, 0.65 * h), zr, (0.0, 1.0, 0.0))
    add(33, np.full_like(zb, 0.49 * w), np.linspace(0.15, 0.55, 15) * h, zb, (1.0, 0.0, 0.0))
    add(34, np.full_like(zb, -0.49 * w), np.linspace(0.15, 0.55, 15) * h, zb, (-1.0, 0.0, 0.0))
    zd = np.linspace(-0.20, 0.15, 12) * length
    add(31, np.full_like(zd, 0.49 * w), np.linspace(0.10, 0.58, 12) * h, zd, (1.0, 0.0, 0.0))
    add(32, np.full_like(zd, -0.49 * w), np.linspace(0.10, 0.58, 12) * h, zd, (-1.0, 0.0, 0.0))
    zc = np.linspace(-0.48, 0.48, 20) * length
    add(38, np.full_like(zc, 0.48 * w), np.full_like(zc, 0.25 * h), zc, (1.0, 0.0, 0.0))
    add(38, np.full_like(zc, -0.48 * w), np.full_like(zc, 0.25 * h), zc, (-1.0, 0.0, 0.0))
    add(38, np.linspace(-0.3, 0.3, 8) * w, np.full(8, 0.95 * h), np.linspace(-0.2, 0.2, 8) * length, (0.0, 1.0, 0.0))
    add(8, np.linspace(-0.3, 0.3, 6) * w, np.full(6, 0.80 * h), np.full(6, 0.10 * length), (0.0, 0.6, 0.8))
    add(188, [0.35 * w, -0.35 * w], [0.15 * h, 0.15 * h], [0.30 * length, 0.30 * length], (0.0, 1.0, 0.0))
    add(190, [0.35 * w, -0.35 * w], [0.15 * h, 0.15 * h], [-0.30 * length, -0.30 * length], (0.0, 1.0, 0.0))

    pos_arr = np.asarray(pts, dtype=np.float64)
    nrm_arr = np.asarray(nrms, dtype=np.float64)
    rol_arr = np.asarray(roles, dtype=np.int32)
    lit_arr = np.asarray(lit, dtype=bool)
    s12, _ = MF.synthesize_crush(pos_arr, nrm_arr, rol_arr, box, params=params)
    disp = (s12 - pos_arr) * scale_override
    uv1 = MF.synthesize_decal_uv1(pos_arr, nrm_arr, rol_arr, box, is_lit_lamp=lit_arr)
    return MF.VanillaCarSample(
        spool_id=spool_id,
        model=model,
        positions=pos_arr,
        disp=disp,
        roles=rol_arr,
        normals=nrm_arr,
        uv1=uv1,
        is_lit_lamp=lit_arr,
        box=box,
    )


class TestSynthesizeCrush(unittest.TestCase):
    def test_empty_and_validation(self) -> None:
        s12, w = MF.synthesize_crush(np.empty((0, 3)), None, np.empty((0,), dtype=np.int32), STD_BOX)
        self.assertEqual(s12.shape, (0, 3))
        self.assertEqual(w.shape, (0,))
        with self.assertRaises(ValueError):
            MF.synthesize_crush(np.zeros((4, 2)), None, np.zeros(4, dtype=np.int32), STD_BOX)
        with self.assertRaises(ValueError):
            MF.synthesize_crush(np.zeros((4, 3)), None, np.zeros(3, dtype=np.int32), STD_BOX)
        with self.assertRaises(ValueError):
            MF.synthesize_crush(np.zeros((4, 3)), np.zeros((3, 3)), np.zeros(4, dtype=np.int32), STD_BOX)

    def test_s12_w_always_one(self) -> None:
        pos = np.array([[0.0, 0.3, 2.0], [0.5, 0.5, 0.0], [0.0, 0.3, -2.0], [0.6, 0.2, 1.3]])
        roles = np.array([35, 38, 36, 188], dtype=np.int32)
        _, s12_w = MF.synthesize_crush(pos, None, roles, STD_BOX)
        self.assertTrue(np.all(s12_w == 1.0))

    def test_suspension_exact_inverse_scale(self) -> None:
        pos = np.array([[0.7, 0.25, 1.35], [-0.7, 0.25, 1.35], [0.7, 0.22, -1.35], [-0.7, 0.22, -1.35]])
        roles = np.array([188, 189, 190, 191], dtype=np.int32)
        s12_pos, s12_w = MF.synthesize_crush(pos, None, roles, STD_BOX)
        delta = s12_pos - pos
        np.testing.assert_allclose(delta[:, 0], 0.0, atol=1e-12)
        np.testing.assert_allclose(delta[:, 1], 0.1, atol=1e-12)
        np.testing.assert_allclose(delta[:, 2], 0.0, atol=1e-12)
        # Verify exact 1:1 travel when scaled by Driver.exe 0x008A3746's 10.0f multiplier
        compression = 0.075
        traveled_y = pos[:, 1] + (MF.SUSPENSION_SCALE_ENGINE * compression) * delta[:, 1]
        np.testing.assert_allclose(traveled_y, pos[:, 1] + compression, atol=1e-12)
        # Verify float16 quantization sits right at vanilla's +0.1000..+0.1001 m
        f16_dy = np.float16(s12_pos[:, 1]).astype(np.float64) - pos[:, 1]
        self.assertTrue(np.all(np.abs(f16_dy - 0.1) < 2e-4))
        self.assertTrue(np.all(s12_w == 1.0))

    def test_zero_crush_roles_stay_rigid(self) -> None:
        roles = np.array(sorted(MF.ZERO_CRUSH_ROLES), dtype=np.int32)
        pos = np.column_stack(
            [np.linspace(-0.8, 0.8, len(roles)), np.full(len(roles), 0.6), np.linspace(-1.5, 1.5, len(roles))]
        )
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, STD_BOX)
        np.testing.assert_array_equal(s12_pos, pos)

    def test_front_and_rear_directions(self) -> None:
        pos = np.array(
            [
                [0.0, 0.3, 2.25],  # 35 front bumper
                [0.6, 0.6, 2.15],  # 50 headlight +x
                [-0.6, 0.6, 2.15],  # 51 headlight -x
                [0.0, 0.4, 2.10],  # 37 front structure (pn.z > 0.35)
                [0.0, 0.3, -2.25],  # 36 rear bumper
                [0.4, 0.2, -2.20],  # 15 exhaust +x
                [-0.4, 0.2, -2.20],  # 136 exhaust -x
            ]
        )
        roles = np.array([35, 50, 51, 37, 36, 15, 136], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, STD_BOX)
        dz = s12_pos[:, 2] - pos[:, 2]
        self.assertTrue(np.all(dz[:4] < -0.1))
        self.assertTrue(np.all(dz[4:] > 0.05))

    def test_bonnet_arch_and_lip(self) -> None:
        # Hinge at z=0.8, midpoint at z=1.4, nose lip at z=2.0 (bonnet length bL = 1.2 m)
        pos = np.array([[0.0, 0.9, 0.8], [0.0, 0.85, 1.4], [0.0, 0.8, 2.0]])
        roles = np.array([4, 4, 4], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, STD_BOX)
        d = s12_pos - pos
        np.testing.assert_allclose(d[0], [0.0, 0.0, 0.0], atol=1e-12)
        self.assertAlmostEqual(d[1, 1], MF.DEFAULT_CRUSH_PARAMS.bonnet_y * 1.20, places=9)
        self.assertAlmostEqual(d[2, 2], MF.DEFAULT_CRUSH_PARAMS.bonnet_z * 1.20, places=9)
        self.assertAlmostEqual(d[2, 1], 0.0, places=9)

    def test_short_hood_van_and_engine_bay_crush(self) -> None:
        # Tall van (L=5.10, H=1.90) with a 0.45 m short bonnet (#1316) and under-hood role-38 engine bay.
        van_box = Box((-1.05, -0.50, -2.65), (1.05, 1.40, 2.45))
        bonnet_box = Box((-0.80, 0.29, 1.95), (0.80, 0.57, 2.40))
        pboxes = {MF.BONNET_ROLE: bonnet_box}
        pos = np.array(
            [
                [0.0, 0.55, 1.95],  # 4 bonnet hinge
                [0.0, 0.45, 2.175],  # 4 bonnet mid
                [0.0, 0.30, 2.40],  # 4 bonnet nose lip
                [0.0, 0.10, 2.45],  # 35 front bumper
                [0.0, 0.20, 2.38],  # 38 engine bay front (below bonnet y_max=0.57)
                [0.0, 0.20, 1.95],  # 38 firewall (at bonnet z_min=1.95)
                [0.0, 1.30, 1.60],  # 38 windscreen/roof behind bonnet
            ]
        )
        roles = np.array([4, 4, 4, 35, 38, 38, 38], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, van_box, panel_boxes=pboxes)
        d = s12_pos - pos
        # Short 0.45 m bonnet crushes ~26% of its own length (~-0.119 m), never 82% (-0.37 m)
        self.assertAlmostEqual(d[1, 1], MF.DEFAULT_CRUSH_PARAMS.bonnet_y * 0.45, places=6)
        self.assertAlmostEqual(d[2, 2], MF.DEFAULT_CRUSH_PARAMS.bonnet_z * 0.45, places=6)
        self.assertGreater(d[2, 2], -0.15)
        # Front bumper scales by front_depth (0.50 m), matching bonnet nose
        self.assertAlmostEqual(d[3, 2], MF.DEFAULT_CRUSH_PARAMS.front_z * 0.50, places=6)
        # Engine bay (role 38 under bonnet) crushes comparably to bumper/nose (no rigid poke-through)
        self.assertLess(d[4, 2], -0.09)
        self.assertAlmostEqual(d[4, 2], d[3, 2], delta=0.04)
        # Firewall and cabin roof behind bonnet stay rigid
        np.testing.assert_allclose(d[5], [0.0, 0.0, 0.0], atol=1e-12)
        np.testing.assert_allclose(d[6], [0.0, 0.0, 0.0], atol=1e-12)

    def test_cab_over_without_bonnet_uses_door_front_overhang(self) -> None:
        bus_box = Box((-0.92, -0.55, -1.95), (0.92, 1.20, 2.31))
        pboxes = {31: Box((0.70, -0.26, 0.92), (0.92, 0.93, 1.98))}
        pos = np.array([[0.0, -0.10, 2.31]])
        roles = np.array([35], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, bus_box, panel_boxes=pboxes)
        dz = float(s12_pos[0, 2] - pos[0, 2])
        # front_depth = 2.31 - 1.98 = 0.33 m -> ~-0.074 m (instead of -0.258 m)
        self.assertAlmostEqual(dz, MF.DEFAULT_CRUSH_PARAMS.front_z * 0.33, places=6)

    def test_cab_over_bus_mid_body_doors_clamped_by_windscreen(self) -> None:
        # BUS_TOUR_12 regression (#1316): no bonnet, mid-body doors end at z=0.556 while
        # rigid windscreen reaches z=6.892 on a 14.04 m bus. Front crumple zone must stay
        # strictly ahead of the windscreen (0.0 mm body-vs-windscreen separation).
        bus_box = Box((-1.30, 0.0, -6.94), (1.30, 3.55, 7.11))
        pboxes = {
            31: Box((1.10, 0.20, -1.00), (1.30, 2.10, 0.56)),
            MF.GLASS_ROLE: Box((-1.25, 1.08, 6.30), (1.25, 3.17, 6.89)),
        }
        pos = np.array(
            [
                [0.0, 0.40, 7.11],  # 35 front bumper
                [0.0, 1.08, 6.89],  # 38 body right at lower windscreen edge
                [0.0, 1.08, 6.89],  # 8 windscreen glass at same edge
                [0.0, 0.50, 7.05],  # 38 lower nose valance ahead of windscreen
            ]
        )
        roles = np.array([35, 38, 8, 38], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, bus_box, panel_boxes=pboxes)
        d = s12_pos - pos
        # front_depth = 7.11 - 6.89 = 0.22 m (NOT 6.55 m from mid-body door!)
        self.assertAlmostEqual(d[0, 2], MF.DEFAULT_CRUSH_PARAMS.front_z * 0.22, places=6)
        self.assertGreater(d[0, 2], -0.08)
        # Exact zero separation between body (role 38) and windscreen (role 8) at windscreen edge
        np.testing.assert_allclose(s12_pos[1], s12_pos[2], atol=1e-12)
        np.testing.assert_allclose(d[1], [0.0, 0.0, 0.0], atol=1e-12)
        self.assertLess(d[3, 2], -0.01)

    def test_extended_bonnet_box_clamped_by_windscreen(self) -> None:
        # POR_997GT3RS_07 / ACU_66_ARX02a_09 / POR_550ASpyder_56 regression (#1316):
        # a bonnet box extending behind the windscreen must not crush the cabin or blow up bonnet_y.
        car_box = Box((-0.95, -0.04, -2.23), (0.95, 1.20, 2.32))
        pboxes = {
            MF.BONNET_ROLE: Box((-0.75, 0.12, -1.15), (0.75, 1.07, 2.10)),
            MF.GLASS_ROLE: Box((-0.70, 0.72, 0.14), (0.70, 1.14, 0.90)),
        }
        pos = np.array(
            [
                [0.0, 0.72, 0.90],  # 38 body right at windscreen base
                [0.0, 0.72, 0.90],  # 8 windscreen glass at same edge
                [0.0, 0.80, -0.50],  # 4 stray rear bonnet vertex behind windscreen
                [0.0, 0.55, 1.50],  # 4 true front bonnet midpoint (0.90..2.10 -> bL=1.20)
                [0.0, 0.35, 2.10],  # 4 true front bonnet nose lip
                [0.0, 0.25, 2.32],  # 35 front bumper (front_depth = 2.32 - 0.90 = 1.42)
            ]
        )
        roles = np.array([38, 8, 4, 4, 4, 35], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, car_box, panel_boxes=pboxes)
        d = s12_pos - pos
        # Exact zero body-vs-windscreen separation and rigid rear hood geometry
        np.testing.assert_allclose(s12_pos[0], s12_pos[1], atol=1e-12)
        np.testing.assert_allclose(d[2], [0.0, 0.0, 0.0], atol=1e-12)
        # Bonnet arch & nose scale by effective front bonnet length 1.20 m (NOT 3.25 m!)
        self.assertAlmostEqual(d[3, 1], MF.DEFAULT_CRUSH_PARAMS.bonnet_y * 1.20, places=6)
        self.assertAlmostEqual(d[4, 2], MF.DEFAULT_CRUSH_PARAMS.bonnet_z * 1.20, places=6)
        self.assertAlmostEqual(d[5, 2], MF.DEFAULT_CRUSH_PARAMS.front_z * 1.42, places=6)

    def test_rear_mounted_role4_ignored_for_front_crush(self) -> None:
        # Vanilla VW Camper 259 regression (#1316): rear-mounted role 4 engine lid must not
        # inflate front_depth to the whole car length or receive front bonnet crush.
        camper_box = Box((-0.90, 0.0, -2.07), (0.90, 1.86, 2.21))
        pboxes = {
            MF.BONNET_ROLE: Box((-0.50, 0.40, -2.01), (0.50, 0.80, -1.92)),
            MF.GLASS_ROLE: Box((-0.80, 1.00, 1.75), (0.80, 1.65, 1.92)),
        }
        pos = np.array(
            [
                [0.0, 0.30, 2.21],  # 35 front bumper (front_depth = 2.21 - 1.92 = 0.29)
                [0.0, 0.60, -1.96],  # 4 rear-mounted engine lid
            ]
        )
        roles = np.array([35, 4], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, camper_box, panel_boxes=pboxes)
        d = s12_pos - pos
        self.assertAlmostEqual(d[0, 2], MF.DEFAULT_CRUSH_PARAMS.front_z * 0.29, places=6)
        self.assertGreater(d[0, 2], -0.10)
        np.testing.assert_allclose(d[1], [0.0, 0.0, 0.0], atol=1e-12)

    def test_front_wings_outward_flare(self) -> None:
        pos = np.array(
            [[0.9, 0.5, 0.8], [0.9, 0.5, 1.4], [0.9, 0.5, 2.0], [-0.9, 0.5, 0.8], [-0.9, 0.5, 1.4], [-0.9, 0.5, 2.0]]
        )
        roles = np.array([33, 33, 33, 34, 34, 34], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, STD_BOX)
        d = s12_pos - pos
        # Left (+x) flares +x, right (-x) flares -x at midpoint; both push -z at nose
        self.assertGreater(d[1, 0], 0.02)
        self.assertAlmostEqual(d[1, 0], -d[4, 0], places=12)
        self.assertAlmostEqual(d[2, 2], MF.DEFAULT_CRUSH_PARAMS.wing_z * 1.20, places=9)
        self.assertAlmostEqual(d[2, 2], d[5, 2], places=12)

    def test_boot_and_hatch_rear_lip(self) -> None:
        # Front hinge at z=-1.0, rear lip at z=-2.2
        pos = np.array([[0.0, 0.9, -1.0], [0.0, 0.85, -2.2], [0.0, 0.9, -1.0], [0.0, 0.85, -2.2]])
        roles = np.array([5, 5, 124, 124], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, STD_BOX)
        d = s12_pos - pos
        np.testing.assert_allclose(d[0], [0.0, 0.0, 0.0], atol=1e-12)
        self.assertGreater(d[1, 1], 0.04)
        self.assertGreater(d[1, 2], 0.08)
        np.testing.assert_allclose(d[1], d[3], atol=1e-12)

    def test_chassis_waist_and_end_gating(self) -> None:
        # Roof (pn.y > 0.35), mid-sill (|pn.z| < 0.5), lower rear (pn.z = -1, pn.y = -1)
        pos = np.array([[0.0, 1.35, -2.20], [0.9, 0.2, 0.0], [0.9, 0.1, -2.25]])
        roles = np.array([38, 38, 38], dtype=np.int32)
        s12_pos, _ = MF.synthesize_crush(pos, None, roles, STD_BOX)
        d = s12_pos - pos
        np.testing.assert_allclose(d[0], [0.0, 0.0, 0.0], atol=1e-12)
        np.testing.assert_allclose(d[1], [0.0, 0.0, 0.0], atol=1e-12)
        self.assertGreater(d[2, 2], 0.10)

    def test_degenerate_flat_panel_and_panel_boxes(self) -> None:
        pos = np.array([[0.0, 0.8, 1.5]])
        roles = np.array([4], dtype=np.int32)
        s12_a, _ = MF.synthesize_crush(pos, None, roles, STD_BOX)
        self.assertTrue(np.isfinite(s12_a).all())
        pbox = {4: Box((-0.7, 0.7, 0.9), (0.7, 0.9, 2.1))}
        s12_b, _ = MF.synthesize_crush(pos, None, roles, STD_BOX, panel_boxes=pbox)
        # z=1.5 is midpoint of [0.9, 2.1] (bL=1.2) -> peak upward arch
        self.assertAlmostEqual(s12_b[0, 1] - pos[0, 1], MF.DEFAULT_CRUSH_PARAMS.bonnet_y * 1.20, places=9)


class TestSynthesizeDecalUv1(unittest.TestCase):
    def test_empty_and_validation(self) -> None:
        uv = MF.synthesize_decal_uv1(np.empty((0, 3)), None, np.empty((0,), dtype=np.int32), STD_BOX)
        self.assertEqual(uv.shape, (0, 2))
        with self.assertRaises(ValueError):
            MF.synthesize_decal_uv1(
                np.empty((0, 3)), None, np.empty((0,), dtype=np.int32), STD_BOX, is_plate=np.zeros(1, bool)
            )
        with self.assertRaises(ValueError):
            MF.synthesize_decal_uv1(
                np.empty((0, 3)), None, np.empty((0,), dtype=np.int32), STD_BOX, is_lit_lamp=np.zeros(1, bool)
            )
        with self.assertRaises(ValueError):
            MF.synthesize_decal_uv1(
                np.zeros((2, 3)), None, np.zeros(2, dtype=np.int32), STD_BOX, is_plate=np.zeros(3, bool)
            )

    def test_all_nonlit_roles_disjoint_from_shatter_tile(self) -> None:
        all_roles = sorted(
            set(MF.DECAL_ROLE_TILES) | {38, 37, 40, 41, 50, 51, 15, 136, 14, 1, 8, 155, 156, 188, 190, 0}
        )
        pts, nrms, roles = [], [], []
        rng = np.random.default_rng(42)
        for r in all_roles:
            p = rng.uniform(STD_BOX.lo, STD_BOX.hi, size=(32, 3))
            n = rng.normal(size=(32, 3))
            n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-6)
            pts.append(p)
            nrms.append(n)
            roles.append(np.full(32, r, dtype=np.int32))
        pos = np.concatenate(pts, axis=0)
        nrm = np.concatenate(nrms, axis=0)
        rol = np.concatenate(roles, axis=0)
        uv = MF.synthesize_decal_uv1(pos, nrm, rol, STD_BOX)
        self.assertTrue(np.isfinite(uv).all())
        self.assertTrue((uv >= 0.0).all() and (uv <= 1.0).all())
        self.assertEqual(int(MF.in_lamp_shatter_tile(uv).sum()), 0)

    def test_left_vs_right_opposite_vertical_sign(self) -> None:
        # Left (+x) panels use -y (low y -> higher v on bottom/middle strips);
        # Right (-x) panels use +y (low y -> lower v on top strip).
        for left_role, right_role in ((33, 34), (31, 32), (54, 55), (52, 53)):
            pos = np.array(
                [
                    [0.9, 0.15, 0.5],
                    [0.9, 0.80, 0.5],
                    [-0.9, 0.15, 0.5],
                    [-0.9, 0.80, 0.5],
                ]
            )
            roles = np.array([left_role, left_role, right_role, right_role], dtype=np.int32)
            uv = MF.synthesize_decal_uv1(pos, None, roles, STD_BOX)
            self.assertGreater(uv[0, 1], uv[1, 1], f"left role {left_role} must have dv/dy < 0")
            self.assertLess(uv[2, 1], uv[3, 1], f"right role {right_role} must have dv/dy > 0")

    def test_door_waist_clamp(self) -> None:
        # Door with lower sill at y=0.1, beltline at y=0.91 (=0.65*1.4), and window frame at y=1.35.
        pos = np.array([[0.9, 0.10, 0.0], [0.9, 0.91, 0.0], [0.9, 1.35, 0.0]])
        roles = np.array([31, 31, 31], dtype=np.int32)
        uv = MF.synthesize_decal_uv1(pos, None, roles, STD_BOX)
        v_lo, v_hi = MF.DECAL_ROLE_TILES[31][1]
        self.assertAlmostEqual(uv[0, 1], v_hi, places=6)
        self.assertAlmostEqual(uv[1, 1], v_lo, places=6)
        self.assertAlmostEqual(uv[2, 1], v_lo, places=6)

    def test_chassis_waist_and_normal_gating(self) -> None:
        pos = np.array(
            [
                [0.0, 1.30, 0.0],  # roof (y_rel > 0.65) -> clean
                [0.9, 1.10, -1.0],  # upper pillar (y_rel > 0.65) -> clean
                [0.5, 0.20, -1.0],  # floor/underbody (|nx| <= 0.4) -> clean
                [0.9, 0.15, -1.5],  # lower left rear quarter -> bottom strip
                [0.9, 0.70, -1.5],  # upper-lower left rear quarter -> bottom strip (smaller v)
                [-0.9, 0.15, -1.5],  # lower right rear quarter -> top strip
                [-0.9, 0.70, -1.5],  # upper-lower right rear quarter -> top strip (larger v)
            ]
        )
        nrm = np.array(
            [
                [0.0, 1.0, 0.0],
                [0.9, 0.4, 0.0],
                [0.1, -0.99, 0.0],
                [0.95, 0.0, 0.0],
                [0.95, 0.0, 0.0],
                [-0.95, 0.0, 0.0],
                [-0.95, 0.0, 0.0],
            ]
        )
        roles = np.full(len(pos), 38, dtype=np.int32)
        uv = MF.synthesize_decal_uv1(pos, nrm, roles, STD_BOX)
        for i in range(3):
            np.testing.assert_allclose(uv[i], MF.DECAL_CLEAN_UV1, atol=1e-9)
        self.assertGreater(uv[3, 1], uv[4, 1])  # left: -y
        self.assertGreaterEqual(uv[4, 1], MF.CHASSIS_SIDE_V_LEFT[0] - 1e-9)
        self.assertLess(uv[5, 1], uv[6, 1])  # right: +y
        self.assertLessEqual(uv[6, 1], MF.CHASSIS_SIDE_V_RIGHT[1] + 1e-9)

    def test_lit_lamps_plates_and_glass_routing(self) -> None:
        # All 4 corner lamps (FL, FR, RL, RR), each 20 cm wide x 15 cm tall, plus plate, glass, and unlit bezel.
        pos = np.array(
            [
                [0.55, 0.50, 2.20],  # FL lit headlight (x > 0, z > 0)
                [0.75, 0.65, 2.20],
                [-0.75, 0.50, 2.20],  # FR lit headlight (x < 0, z > 0)
                [-0.55, 0.65, 2.20],
                [0.55, 0.55, -2.20],  # RL lit taillight (x > 0, z < 0)
                [0.75, 0.70, -2.20],
                [-0.75, 0.55, -2.20],  # RR lit taillight (x < 0, z < 0)
                [-0.55, 0.70, -2.20],
                [0.0, 0.3, 2.25],  # front plate on role 35
                [0.0, 0.9, 1.0],  # glass role 8 (even if lit flag set!)
                [0.5, 0.5, 2.2],  # unlit bezel on role 50
            ]
        )
        roles = np.array([50, 50, 51, 51, 38, 38, 38, 38, 35, 8, 50], dtype=np.int32)
        lit = np.array([True, True, True, True, True, True, True, True, False, True, False], dtype=bool)
        plate = np.array([False, False, False, False, False, False, False, False, True, False, False], dtype=bool)
        uv = MF.synthesize_decal_uv1(pos, None, roles, STD_BOX, is_lit_lamp=lit, is_plate=plate)
        self.assertTrue(MF.in_lamp_shatter_tile(uv[:8]).all())
        tile_u_span = MF.LAMP_SHATTER_UV_U[1] - MF.LAMP_SHATTER_UV_U[0]
        tile_v_span = MF.LAMP_SHATTER_UV_V[1] - MF.LAMP_SHATTER_UV_V[0]
        for start in (0, 2, 4, 6):
            corner = uv[start : start + 2]
            self.assertAlmostEqual(float(corner[:, 0].max() - corner[:, 0].min()), tile_u_span, places=9)
            self.assertAlmostEqual(float(corner[:, 1].max() - corner[:, 1].min()), tile_v_span, places=9)
        for idx in (8, 9, 10):
            np.testing.assert_allclose(uv[idx], MF.DECAL_CLEAN_UV1, atol=1e-9)
        self.assertFalse(MF.in_lamp_shatter_tile(uv[8:]).any())

    def test_triangle_uv1_splits_tall_van_waist_seam(self) -> None:
        # Tall van left flank (+x) with two quads meeting along beltline y_rel=0.59:
        # lower quad y_rel in [0.10, 0.59] -> side strip, upper quad y_rel in [0.59, 0.88] -> clean (#1317).
        van_box = Box((-1.0, 0.0, -2.5), (1.0, 2.0, 2.5))
        pos = np.array(
            [
                [1.0, 0.20, -1.0],  # 0 bottom-rear (y_rel=0.10)
                [1.0, 0.20, 0.0],  # 1 bottom-front (y_rel=0.10)
                [1.0, 1.18, -1.0],  # 2 beltline-rear (y_rel=0.59, shared!)
                [1.0, 1.18, 0.0],  # 3 beltline-front (y_rel=0.59, shared!)
                [1.0, 1.76, -1.0],  # 4 roof-rear (y_rel=0.88)
                [1.0, 1.76, 0.0],  # 5 roof-front (y_rel=0.88)
            ]
        )
        nrm = np.tile([1.0, 0.0, 0.0], (len(pos), 1))
        roles = np.full(len(pos), 38, dtype=np.int32)
        # Outward (+x) CCW triangles: (0,1,3), (0,3,2) lower; (2,3,5), (2,5,4) upper.
        tris = np.array([[0, 3, 1], [0, 2, 3], [2, 5, 3], [2, 4, 5]], dtype=np.int64)
        res = MF.synthesize_decal_uv1_triangles(pos, nrm, roles, tris, van_box)
        all_uv = np.vstack([res.uv1, res.split_uv1]) if len(res.split_uv1) else res.uv1
        # Shared beltline vertices 2 and 3 must be split into 2 copies (one side strip, one clean).
        self.assertEqual(len(res.split_src), 2)
        self.assertEqual(set(res.split_src.tolist()), {2, 3})
        # Every triangle must have zero cross-chart jump (max dv < 0.16, max du < 0.20).
        tri_uv = all_uv[res.tris]
        du = tri_uv[:, :, 0].max(axis=1) - tri_uv[:, :, 0].min(axis=1)
        dv = tri_uv[:, :, 1].max(axis=1) - tri_uv[:, :, 1].min(axis=1)
        self.assertTrue((dv < 0.16).all(), f"unexpected dv span: {dv}")
        self.assertTrue((du < 0.20).all(), f"unexpected du span: {du}")
        # Both upper quad triangles must sit cleanly on DECAL_CLEAN_UV1 (no saw-tooth diagonal).
        for ti in (2, 3):
            np.testing.assert_allclose(tri_uv[ti], np.tile(MF.DECAL_CLEAN_UV1, (3, 1)), atol=1e-9)
        # Both lower quad triangles must sit inside CHASSIS_SIDE_V_LEFT.
        for ti in (0, 1):
            self.assertTrue((tri_uv[ti, :, 1] >= MF.CHASSIS_SIDE_V_LEFT[0] - 1e-9).all())
            self.assertTrue((tri_uv[ti, :, 1] <= MF.CHASSIS_SIDE_V_LEFT[1] + 1e-9).all())
        self.assertEqual(int(MF.in_lamp_shatter_tile(all_uv).sum()), 0)

    def test_triangle_uv1_splits_normal_and_door_seams_without_shatter_leaks(self) -> None:
        # Roof-shoulder triangle (horizontal, +y normal) sharing edge with side triangle (+x normal).
        pos = np.array(
            [
                [0.95, 0.20, 0.0],
                [0.95, 0.20, 0.5],
                [0.95, 0.70, 0.0],
                [0.95, 0.70, 0.5],
                [0.40, 0.70, 0.0],
                [0.40, 0.70, 0.5],
            ]
        )
        roles = np.full(len(pos), 38, dtype=np.int32)
        tris = np.array([[0, 3, 1], [0, 2, 3], [2, 5, 3], [2, 4, 5]], dtype=np.int64)
        res = MF.synthesize_decal_uv1_triangles(pos, None, roles, tris, STD_BOX)
        all_uv = np.vstack([res.uv1, res.split_uv1])
        tri_uv = all_uv[res.tris]
        dv = tri_uv[:, :, 1].max(axis=1) - tri_uv[:, :, 1].min(axis=1)
        self.assertTrue((dv < 0.16).all())
        np.testing.assert_allclose(tri_uv[2], np.tile(MF.DECAL_CLEAN_UV1, (3, 1)), atol=1e-9)
        np.testing.assert_allclose(tri_uv[3], np.tile(MF.DECAL_CLEAN_UV1, (3, 1)), atol=1e-9)

        # Mixed lit/unlit triangle must never place an unlit vertex into the shatter tile (#916).
        lit = np.array([True, False, False, False, False, False], dtype=bool)
        res_mix = MF.synthesize_decal_uv1_triangles(pos, None, roles, tris, STD_BOX, is_lit_lamp=lit)
        all_uv_mix = np.vstack([res_mix.uv1, res_mix.split_uv1]) if len(res_mix.split_uv1) else res_mix.uv1
        self.assertEqual(int(MF.in_lamp_shatter_tile(all_uv_mix).sum()), 0)

        # Door (role 31) upper window frame (y_rel > 0.65) splits cleanly to DECAL_CLEAN_UV1.
        d_pos = np.array(
            [
                [0.95, 0.20, -0.3],
                [0.95, 0.20, 0.3],
                [0.95, 0.85, -0.3],
                [0.95, 0.85, 0.3],
                [0.95, 1.30, -0.3],
                [0.95, 1.30, 0.3],
            ]
        )
        d_roles = np.full(len(d_pos), 31, dtype=np.int32)
        res_d = MF.synthesize_decal_uv1_triangles(d_pos, None, d_roles, tris, STD_BOX)
        all_uv_d = np.vstack([res_d.uv1, res_d.split_uv1])
        tri_uv_d = all_uv_d[res_d.tris]
        np.testing.assert_allclose(tri_uv_d[2], np.tile(MF.DECAL_CLEAN_UV1, (3, 1)), atol=1e-9)
        np.testing.assert_allclose(tri_uv_d[3], np.tile(MF.DECAL_CLEAN_UV1, (3, 1)), atol=1e-9)
        self.assertTrue((tri_uv_d[0, :, 1] >= MF.DECAL_ROLE_TILES[31][1][0] - 1e-9).all())


class TestFittingAndLoo(unittest.TestCase):
    def test_synthetic_fit_and_loo_exact_recovery(self) -> None:
        truth = MF.DEFAULT_CRUSH_PARAMS
        sizes = [
            (1.75, 1.25, 4.10),
            (1.85, 1.35, 4.45),
            (1.95, 1.45, 4.80),
            (2.05, 1.65, 5.10),
            (1.80, 1.30, 4.30),
            (1.90, 1.40, 4.60),
            (2.00, 1.50, 4.95),
            (1.70, 1.20, 3.90),
        ]
        # Include 2 pair spool IDs (227, 125) so pair metrics are exercised too
        sids = [227, 125, 1001, 1002, 1003, 1004, 1005, 1006]
        samples = [
            _synthetic_car(sid, f"Car_{i}", sz, truth) for i, (sid, sz) in enumerate(zip(sids, sizes, strict=True))
        ]
        fitted = MF.fit_crush_params(samples)
        for field_name, _ in MF._CRUSH_TERM_AXIS:
            self.assertAlmostEqual(getattr(fitted, field_name), getattr(truth, field_name), places=10)

        report = MF.run_loo(samples=samples, include_desanne_nn=False)
        self.assertEqual(report.n_crushable, 8)
        self.assertEqual(report.n_eval, 8)
        self.assertEqual(report.n_pairs, 2)
        self.assertLess(report.loo_146[0], 1e-6)
        self.assertLess(report.loo_48[0], 1e-6)
        self.assertLess(report.holdout_48[0], 1e-6)
        self.assertEqual(report.uv1_shatter_leaks, 0)

    def test_median_fitter_ignores_outlier_car(self) -> None:
        truth = MF.DEFAULT_CRUSH_PARAMS
        samples = [_synthetic_car(i, f"Car_{i}", (1.9, 1.4, 4.5), truth) for i in range(1, 10)]
        samples.append(_synthetic_car(99, "Outlier", (1.9, 1.4, 4.5), truth, scale_override=10.0))
        fitted = MF.fit_crush_params(samples)
        for field_name, _ in MF._CRUSH_TERM_AXIS:
            self.assertAlmostEqual(getattr(fitted, field_name), getattr(truth, field_name), places=10)

    @unittest.skipUnless(VANILLA_SP.is_file(), "requires out/vanilla/Install/dngvehicles.sp")
    def test_vanilla_strict_loo_and_uv1_parity(self) -> None:
        report = MF.run_loo(VANILLA_SP, include_desanne_nn=False)
        self.assertEqual(report.n_crushable, 147)
        self.assertEqual(report.n_eval, 146)
        self.assertEqual(report.n_pairs, 48)
        for field_name, _ in MF._CRUSH_TERM_AXIS:
            self.assertAlmostEqual(
                getattr(MF.DEFAULT_CRUSH_PARAMS, field_name),
                getattr(report.full_params, field_name),
                places=4,
                msg=f"DEFAULT_CRUSH_PARAMS.{field_name} drifted from vanilla fleet fit",
            )
        # Strict LOO must beat Desanne 266 baseline (114.7 mm on 146, 108.9 mm on 48) by > 25%
        self.assertLess(report.loo_146[0], 88.0)
        self.assertLess(report.loo_146[1], 99.0)
        self.assertLess(report.loo_48[0], 81.0)
        self.assertLess(report.lmfo_146[0], 88.0)
        self.assertLess(report.holdout_48[0], 81.0)
        self.assertEqual(report.uv1_shatter_leaks, 0)
        self.assertGreater(report.uv1_total_nonlit, 700_000)
        self.assertLess(report.uv1_role_mae_48[4][0], 0.025)
        self.assertLess(report.uv1_role_mae_48[35][0], 0.045)
        self.assertLess(report.uv1_role_mae_48[31][1], 0.025)
        self.assertTrue(math.isfinite(report.loo_146[1]))


if __name__ == "__main__":
    unittest.main()
