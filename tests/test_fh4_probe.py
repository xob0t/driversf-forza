"""Offline checks for the isolated FH4 RX-7 experiment."""

import unittest
from types import SimpleNamespace as Obj

import numpy as np
from tools.re import fh4_rx7 as probe

from dsfforza.convert import decals, forza_materials
from dsfforza.formats import carbin


class FH4ProbeTest(unittest.TestCase):
    def test_stock_requires_stock_parent(self):
        part = Obj(
            upgrades={
                i: Obj(id=i, is_stock=stock, parent_is_stock=parent)
                for i, stock, parent in [(1, True, True), (2, True, False), (3, False, True)]
            },
            models=[Obj(upgrade_ids=ids, model=i) for i, ids in enumerate([[1, 2], [2], [3]])],
        )
        scene = Obj(upgradable_parts=[part], part_wheels=Obj(models=["wheel"]))
        self.assertEqual(list(probe.stock(scene)), [0, "wheel"])

    def test_live_paint_without_donor_decal(self):
        mesh = Obj(name="hood_a_LODS0", render_pass=16)
        panel, tech = probe.target(Obj(type="Hood"), mesh, "carpaint")
        self.assertEqual(panel, "hooda")
        self.assertEqual(forza_materials.classify(tech)[0], forza_materials.PAINT)
        self.assertNotIn(tech, decals.EXTERIOR)
        self.assertIsNone(probe.target(Obj(type="Hood"), mesh, "chrome"))
        self.assertIsNone(probe.target(Obj(type="Wheels"), Obj(render_pass=20), "blur_lip"))

    def test_no_second_layer_over_donor_glass_borders(self):
        windows = Obj(type="Windows")
        self.assertEqual(probe.target(windows, Obj(name="glassLF_a_LODS0"), "gls_window"), ("glassLF", "window"))
        for pane in ("glassF", "glassR"):
            mesh = Obj(name=pane + "_a_LODS0")
            self.assertIsNone(probe.target(windows, mesh, "gls_winddow"))
            self.assertIsNone(probe.target(windows, mesh, "gls_window"))

    def test_rotation_preserves_winding(self):
        pts = [(1.0, 2.0, 3.0), (2.0, 2.0, 3.0), (1.0, 3.0, 3.0)]
        model = Obj(process_mesh=lambda _mesh: ("", [(0, 1, 2)], pts, [(0.0, 0.0, 1.0)] * 3, 0, False))
        verts, idx = probe.decode(Obj(type="Hood", bone_name="<root>"), model, Obj(name="hood"), 0.0)
        a, b, c = np.array([v.position for v in verts])[idx]
        np.testing.assert_equal(a, [-1.0, 3.0, 2.0])
        np.testing.assert_equal(np.cross(b - a, c - a), verts[0].normal)
        verts, _ = probe.decode(Obj(type="Wheels"), model, Obj(name="wheel"), 0.1125)
        self.assertAlmostEqual(verts[0].position[0], -1.1125)

    def test_graft_preserves_lamps_and_other_lods(self):
        vertex = carbin.Vertex((0.0, 0.0, 0.0), (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0))
        zero = (0.0, 0.0, 0.0)
        panel = carbin.Section("bumperFa", zero, zero, zero, lod_vertices=[vertex] * 3)
        panel.subsections = [
            carbin.SubSection(name, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2])
            for name, lod in [("body", 1), ("oldhead", 1), ("body", 3)]
        ]
        original = panel.subsections[1:]
        probe.replace_meshes(panel, {(1, "body_fh4"): [([vertex] * 3, np.arange(3)), ([vertex] * 3, np.arange(3))]})
        self.assertEqual(panel.subsections[:2], original)
        self.assertEqual(panel.subsections[-1].indices, [3, 4, 5, 6, 7, 8])
        self.assertEqual(len(panel.subsections), 3)
