"""Unit tests for DriverEye cowl / windshield-base visibility culling fixes."""

from __future__ import annotations

import contextlib
import unittest
from unittest import mock

from dsfforza import _accel
from dsfforza.convert import fh4_emboss
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit import visibility
from dsfforza.formats import carbin
from dsfforza.formats.vo3d import VO3D, patch_vo3d

_XFORM = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)


@contextlib.contextmanager
def _no_accel():
    with (
        mock.patch.object(_accel, "visible_triangles_eye", return_value=False),
        mock.patch.object(_accel, "visibility_raster", return_value=None),
    ):
        yield


def _quad_z(
    name: str,
    material: str,
    z: float,
    *,
    x0: float = -0.4,
    x1: float = 0.4,
    y0: float = -0.4,
    y1: float = 0.4,
    front_toward_pos_z: bool = True,
) -> carbin.Section:
    """Create a 2-triangle quad on plane Z=z in Forza space.

    With `front_toward_pos_z=True`, `cross(p1 - p0, p2 - p0)` points along `+Z`
    (front-facing from an eye at `z_eye > z`, matching Forza's CCW front-facing convention).
    """
    nrm = (0.0, 0.0, 1.0 if front_toward_pos_z else -1.0)
    verts = [
        carbin.Vertex((x0, y0, z), (0.0, 0.0), (0.0, 0.0), nrm),
        carbin.Vertex((x1, y0, z), (1.0, 0.0), (0.0, 0.0), nrm),
        carbin.Vertex((x1, y1, z), (1.0, 1.0), (0.0, 0.0), nrm),
        carbin.Vertex((x0, y1, z), (0.0, 1.0), (0.0, 0.0), nrm),
    ]
    indices = [0, 1, 2, 0, 2, 3] if front_toward_pos_z else [0, 2, 1, 0, 3, 2]
    sub = carbin.SubSection(material, 0, 4, _XFORM, indices)
    return carbin.Section(name, (0.0,) * 3, (0.0,) * 3, (1.0,) * 3, lod0_vertices=verts, subsections=[sub])


class TestCockpitVisibilityCowl(unittest.TestCase):
    def test_cutout_materials_do_not_occlude_cowl(self):
        eyes = [(0.0, 0.0, 0.0)]
        cowl = _quad_z("body", "dsf_trim_art", -1.2, x0=-0.15, x1=0.15, y0=-0.15, y1=0.15)

        # Sanity: opaque materials at z=-0.8 completely occlude the cowl at z=-1.2.
        for opaque_mat in ("interior", "dsf_trim_art", fh4_emboss.EMBOSS_OPAQUE):
            front = _quad_z("interior", opaque_mat, -0.8)
            kept = visibility.visible_triangles([cowl, front], eyes, resolution=64)
            self.assertNotIn((0, 0), kept, msg=f"opaque {opaque_mat} should occlude cowl")
            self.assertEqual(kept[(1, 0)], {0, 1})

        # Cutout materials at z=-0.8 must NOT occlude the solid cowl behind them.
        for cutout_mat in (
            "cockpit_badge",
            fm.CABIN_BADGES,
            fh4_emboss.EMBOSS_CUTOUT,
            "emblem",
            "badge",
            "badge2",
            "badge.fh4",
            "grille1_alpha",
            "grille2_alpha",
            "defrost_lines",
            "z_gauge_emissive_alpha",
            "interior_banner.fh4",
        ):
            front = _quad_z("interior", cutout_mat, -0.8)
            kept_acc = visibility.visible_triangles([cowl, front], eyes, resolution=64)
            with _no_accel():
                kept_py = visibility.visible_triangles([cowl, front], eyes, resolution=64)
            self.assertEqual(kept_acc, kept_py, msg=f"parity mismatch for {cutout_mat}")
            self.assertEqual(kept_acc.get((0, 0)), {0, 1}, msg=f"{cutout_mat} must not occlude cowl")
            self.assertEqual(kept_acc.get((1, 0)), {0, 1}, msg=f"{cutout_mat} itself must be kept")

    def test_backfacing_blocker_does_not_occlude_cowl_with_accel_parity(self):
        eyes = [(0.0, 0.0, 0.0)]
        cowl = _quad_z("body", "dsf_trim_art", -1.2, x0=-0.15, x1=0.15, y0=-0.15, y1=0.15, front_toward_pos_z=True)

        # Back-facing opaque card in front of the cowl (normal -Z, away from eye at z=0):
        # invisible under D3DCULL_CW and must NOT write depth or cull the front-facing cowl.
        bf_blocker = _quad_z("interior", "interior", -0.8, front_toward_pos_z=False)
        kept_acc = visibility.visible_triangles([cowl, bf_blocker], eyes, resolution=64)
        with _no_accel():
            kept_py = visibility.visible_triangles([cowl, bf_blocker], eyes, resolution=64)
        self.assertEqual(kept_acc, kept_py)
        self.assertEqual(kept_acc.get((0, 0)), {0, 1})
        self.assertNotIn((1, 0), kept_acc)

        # Same card front-facing (+Z, toward eye at z=0) DOES occlude the cowl.
        ff_blocker = _quad_z("interior", "interior", -0.8, front_toward_pos_z=True)
        kept_ff_acc = visibility.visible_triangles([cowl, ff_blocker], eyes, resolution=64)
        with _no_accel():
            kept_ff_py = visibility.visible_triangles([cowl, ff_blocker], eyes, resolution=64)
        self.assertEqual(kept_ff_acc, kept_ff_py)
        self.assertNotIn((0, 0), kept_ff_acc)
        self.assertEqual(kept_ff_acc.get((1, 0)), {0, 1})

        # Multi-eye union: card back-facing from eye 0 (z=0) but front-facing from eye 1 (z=-1.5)
        # still does not occlude cowl at eye 0, yet IS kept because it is front-facing from eye 1.
        multi_eyes = [(0.0, 0.0, 0.0), (0.0, 0.0, -1.5)]
        kept_multi_acc = visibility.visible_triangles([cowl, bf_blocker], multi_eyes, resolution=64)
        with _no_accel():
            kept_multi_py = visibility.visible_triangles([cowl, bf_blocker], multi_eyes, resolution=64)
        self.assertEqual(kept_multi_acc, kept_multi_py)
        self.assertEqual(kept_multi_acc.get((0, 0)), {0, 1})
        self.assertEqual(kept_multi_acc.get((1, 0)), {0, 1})

    def test_detachable_hood_does_not_occlude_cowl_but_is_culled_by_dash(self):
        eyes = [(0.0, 0.0, 0.0)]
        # Stationary dashboard blocks lower half (y in [-0.6, 0.0]) at z=-0.6.
        dash = _quad_z("interior", "interior", -0.6, x0=-0.6, x1=0.6, y0=-0.6, y1=0.0)
        # Stationary cowl sits in upper half behind the hood (y in [0.05, 0.35]) at z=-1.5.
        cowl = _quad_z("body", "dsf_trim_art", -1.5, x0=-0.25, x1=0.25, y0=0.05, y1=0.35)
        # Detachable hood has two quads at z=-1.0:
        #   tris 0, 1 in upper half (visible above dash, directly in front of cowl)
        #   tris 2, 3 in lower half (completely occluded behind opaque dash)
        nrm = (0.0, 0.0, 1.0)
        h_verts = [
            # Upper quad (visible, covers cowl)
            carbin.Vertex((-0.5, 0.02, -1.0), (0.0, 0.0), (0.0, 0.0), nrm),
            carbin.Vertex((0.5, 0.02, -1.0), (1.0, 0.0), (0.0, 0.0), nrm),
            carbin.Vertex((0.5, 0.5, -1.0), (1.0, 1.0), (0.0, 0.0), nrm),
            carbin.Vertex((-0.5, 0.5, -1.0), (0.0, 1.0), (0.0, 0.0), nrm),
            # Lower quad (hidden behind dash)
            carbin.Vertex((-0.2, -0.45, -1.0), (0.0, 0.0), (0.0, 0.0), nrm),
            carbin.Vertex((0.2, -0.45, -1.0), (1.0, 0.0), (0.0, 0.0), nrm),
            carbin.Vertex((0.2, -0.15, -1.0), (1.0, 1.0), (0.0, 0.0), nrm),
            carbin.Vertex((-0.2, -0.15, -1.0), (0.0, 1.0), (0.0, 0.0), nrm),
        ]
        for hood_name in ("hooda", "hood", "hooda_vent"):
            hood = carbin.Section(
                hood_name,
                (0.0,) * 3,
                (0.0,) * 3,
                (1.0,) * 3,
                lod0_vertices=h_verts,
                subsections=[carbin.SubSection("body", 0, 4, _XFORM, [0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7])],
            )
            kept_acc = visibility.visible_triangles([dash, cowl, hood], eyes, resolution=64)
            with _no_accel():
                kept_py = visibility.visible_triangles([dash, cowl, hood], eyes, resolution=64)
            self.assertEqual(kept_acc, kept_py, msg=f"parity mismatch for {hood_name}")
            # Stationary cowl behind hood MUST survive.
            self.assertEqual(kept_acc.get((1, 0)), {0, 1}, msg=f"{hood_name} must not occlude stationary cowl")
            # Visible upper hood tris survive, while lower hood tris behind dash ARE culled.
            self.assertEqual(kept_acc.get((2, 0)), {0, 1}, msg=f"{hood_name} lower tris behind dash must cull")

    def test_cull_offsets_includes_combined_sway_and_spring_forward_corners(self):
        # Host 266 values: p542 = 0.20, p583 = 0.175, p461 = 0.125.
        vo3d = patch_vo3d(VO3D(266, {}).build(), {542: 0.20, 583: 0.175, 461: 0.125})
        offs = visibility.cull_offsets(vo3d)
        dy = round(visibility.GFORCE_SWAY_MAX * visibility.GFORCE_SWAY_Y_SCALE, 6)
        self.assertIn((0.0, dy, -0.20), offs)
        self.assertIn((0.0, 0.125, -0.20), offs)
        # No-host preview set remains 12 eyes.
        self.assertEqual(len(visibility.CULL_OFFSETS), 12)

        # Cowl behind dash brow (y <= 0.0 at z = -0.6): hidden from (0, 0, -0.20) and (0, +0.07, 0),
        # but visible from the combined (0, +0.125, -0.20) spring + speed-advance corner!
        # From (0, 0.07, 0.0) past dash top (y=0.0, z=-0.6): ray at z=-1.0 reaches y = 0.07 - 0.07*(1.0/0.6) = -0.0467.
        # From (0, 0.0, -0.20) past dash top (y=0.0, z=-0.6): ray at z=-1.0 reaches y = 0.0.
        # From (0, 0.125, -0.20) past dash top (y=0.0, z=-0.6): ray at z=-1.0 reaches y = 0.125 - 0.125*(0.8/0.4) = -0.125!
        dash = _quad_z("interior", "interior", -0.6, x0=-0.6, x1=0.6, y0=-0.6, y1=0.0)
        cowl = _quad_z("body", "dsf_trim_art", -1.0, x0=-0.15, x1=0.15, y0=-0.11, y1=-0.06)
        without_combined = [o for o in offs if o not in {(0.0, dy, -0.20), (0.0, 0.125, -0.20)}]
        kept_before = visibility.visible_triangles([dash, cowl], without_combined, resolution=128)
        kept_after = visibility.visible_triangles([dash, cowl], offs, resolution=128)
        self.assertNotIn((1, 0), kept_before)
        self.assertEqual(kept_after.get((1, 0)), {0, 1})


if __name__ == "__main__":
    unittest.main()
