"""Exterior lining selection, attachment boundaries and late damage binding."""

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np

from dsfforza.convert import dsf_materials, fh4
from dsfforza.convert import fh4_backing as ff
from dsfforza.convert.dsf_common import Placement
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.formats import carbin


class BackingTests(unittest.TestCase):
    def setUp(self):
        self.mesh = Obj(
            name="fenders_a_LODS0",
            material_id=0,
            bone_index=0,
            skinning_elements_count=0,
            render_pass=0x11,
            levels_of_detail=2,
        )
        params = Obj(
            shader_name="simplediffuse", parameters={0x57C321A6: Obj(type=1, value=(0.0047769537,) * 3 + (0,))}
        )
        self.mat = Obj(name="backfacingGeo", params=params)
        self.model = Obj(
            draw_groups=1,
            skeleton=Obj(bones=[Obj(name="root")]),
            meshes=[self.mesh],
            materials=[self.mat],
            backing_flags={self.mat.name: 0},
        )
        self.xyz = np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)], float)
        self.sections = {}
        self.skin([1, 0, 3])
        self.body = self.sections["body"]

    def skin(self, indices, tech="body_fh4", lod=1):
        vertices = [carbin.Vertex(tuple(p), (0, 0), (0, 0), (0, 0, 1)) for p in self.xyz]
        fh4.add(self.sections, "body", lod, tech, vertices, np.array(indices))

    def collect(self, first=0, kind="Fenders"):
        decoded = self.xyz, np.tile([0, 0, 1], (len(self.xyz), 1)), 0, np.array([0, 1, 2])
        with patch.object(fh4, "decode", return_value=decoded):
            return list(ff.collect(kind, self.model, 2, self.body, first))

    def test_fixed_assembly_and_source_colour(self):
        (piece,) = self.collect()
        self.assertEqual(piece.colour, (15, 15, 15))
        self.assertEqual(piece.contacts, [(self.body.subsections[0], 0)])
        for obj, key, value in [
            (self.mesh, "name", "fenders_a_LOD0|other"),
            (self.mesh, "name", "fenders_b_LOD0"),
            (self.mesh, "levels_of_detail", 16),
            (self.mesh, "render_pass", 0x31),
            (self.mesh, "skinning_elements_count", 1),
            (self.model.skeleton.bones[0], "name", "boneHood"),
            (self.model, "draw_groups", 0),
            (self.model, "backing_flags", {}),
            (self.mat.params, "shader_name", "other"),
            (self.mat.params, "parameters", {}),
        ]:
            with self.subTest(key=key, value=value), patch.object(obj, key, value):
                self.assertEqual(self.collect(), [])

    def test_only_opposing_paint_boundary_on_this_attachment_and_lod(self):
        self.skin([1, 0, 3], lod=3)
        self.assertEqual(self.collect(first=1), [])
        self.skin([1, 0, 3])
        self.assertEqual(self.collect(), [])  # two faces on the same edge
        self.assertEqual(len(self.collect(first=2)), 1)
        self.skin([0, 1, 3])
        self.assertEqual(self.collect(first=2), [])
        self.assertEqual(self.collect(first=3), [])
        self.skin([1, 0, 3], "dsf_trim_art")
        self.assertEqual(self.collect(first=4), [])

    def test_authored_split_and_mixed_panel_ownership(self):
        points = self.xyz[[0, 1, 2, 1, 3, 2]]
        self.assertEqual(len(list(ff._pieces(points, np.arange(6)))), 2)
        self.assertEqual(len(list(ff._pieces(self.xyz, np.array([0, 1, 2, 1, 3, 2])))), 1)
        self.skin([2, 1, 3])
        (piece,) = self.collect()
        a, b = self.body.subsections
        assign = {(id(a), 0): (13, 16)}
        self.assertIsNone(piece.owner(assign))
        assign[id(b), 0] = (0, 13)
        self.assertIsNone(piece.owner(assign))
        assign[id(b), 0] = (13, 16)
        self.assertEqual(piece.owner(assign), (13, 16))

    def test_platform_requires_its_own_fixed_body_mesh(self):
        self.assertEqual(self.collect(kind="Platform"), [])
        self.mesh.name = "body_a_LODS0"
        self.assertEqual(self.collect(), [])
        self.assertEqual(self.collect(kind="Engine"), [])
        (piece,) = self.collect(kind="Platform")
        self.assertTrue(piece.chassis_only)
        for name in ("body_a_LOD0|other", "body_b_LOD0", "enginebay_a_LOD0"):
            with self.subTest(name=name), patch.object(self.mesh, "name", name):
                self.assertEqual(self.collect(kind="Platform"), [])
        self.model.skeleton.bones.append(Obj(name="boneHood"))
        self.model.meshes.append(Obj(**(vars(self.mesh) | {"bone_index": 1})))
        self.assertEqual(self.collect(kind="Platform"), [])

    def test_platform_trim_needs_paint_and_has_an_equal_vote(self):
        self.skin([2, 1, 3], "chrome")
        self.skin([0, 2, 3], "dsf_trim_art")
        self.assertEqual(self.collect(), [])  # fender contacts remain paint-only
        self.mesh.name = "body_a_LOD3"
        self.assertEqual(self.collect(first=1, kind="Platform"), [])
        (piece,) = self.collect(kind="Platform")
        a, b, c = self.body.subsections
        assign = {(id(s), 0): (0, 0) for s in (a, b, c)}
        self.assertEqual(piece.owner(assign), (0, 0))
        for sub in (b, c):
            self.assertIsNone(piece.owner(assign | {(id(sub), 0): (18, 22)}))
        c.material = "window"
        self.assertEqual(self.collect(kind="Platform"), [])

    def test_late_draw_reuses_exact_swatch_and_groups_by_owner(self):
        (piece,) = self.collect()
        owner = (13, 16)
        assign = {(id(self.body.subsections[0]), 0): owner}
        mat = b"material"
        builder = Builder(b"test", layout={mat: (32, 0)})
        atlas = object.__new__(dsf_materials.Texturing)
        atlas.lift, atlas.tone, atlas.solids, atlas.size = {}, {}, {}, (256, 256)
        textures = Obj(texturing=atlas, installed=Obj(materials={dsf_materials.CHASSIS: mat}))

        def draw(roles):
            return list(ff.draw([piece, piece], 1, [self.body], assign, builder, Placement(0, 0), textures, roles))

        self.assertEqual(draw({owner: 33}), [])
        key = ("swatch", 15, 15, 15, 0)
        atlas.solids[key] = (8, 8)
        self.assertEqual(draw({(0, 0): 38}), [])
        self.assertEqual(builder.subs, [])
        ((pair, drawn),) = draw({owner: 33})
        self.assertEqual((pair, drawn.index_count), (owner, 6))
        self.assertEqual(struct.unpack_from("<2e", builder.buffers[32], 8), atlas.solid_uv(key))
        self.assertEqual(len(self.body.subsections), 1)
        self.mesh.name = "body_a_LODS0"
        (piece,) = self.collect(kind="Platform")
        self.assertEqual(draw({owner: 33}), [])
        self.assertEqual(len(draw({owner: 38})), 1)
