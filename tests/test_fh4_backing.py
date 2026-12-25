"""Exterior lining selection, attachment boundaries and late damage binding."""

import struct
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import dsf_materials, fh4
from dsfforza.convert import fh4_backing as ff
from dsfforza.convert.damage import DamagePlan
from dsfforza.convert.damage.host import Panel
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
            (self.mesh, "bone_index", -1),
            (self.mesh, "bone_index", 1),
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
        self.assertEqual(piece.required_role, 38)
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

    def closed_return(self, extra=None):
        # The backing triangles share an edge in space, but have split
        # indices. Only the first touches paint. The second meets trim
        # on both remaining edges.
        self.mesh.name = "body_a_LODS0"
        self.xyz = np.vstack((self.xyz, [(0, -1, 0), (2, 1, 0), (1, 2, 0)]))
        self.sections = {}
        self.skin([1, 0, 4])
        self.skin([3, 1, 5], "chrome")
        self.skin([2, 3, 6], "dsf_trim_art")
        self.body = self.sections["body"]
        draws = [(self.xyz[[0, 1, 2, 2, 1, 3]], np.arange(6)), (self.xyz, np.array([1, 0, 4, 3, 1, 5, 2, 3, 6]))]
        if extra:
            draws.append((self.xyz, np.array(extra)))
        self.model.meshes = [self.mesh, Obj(**(vars(self.mesh) | {"name": "bodyTrim_a_LODS0"}))]
        if extra:
            self.model.meshes.append(Obj(**(vars(self.mesh) | {"name": "hood_a_LODS0"})))

        def decode(model, mesh):
            p, idx = draws[model.meshes.index(mesh)]
            return p, np.tile([0, 0, 1], (len(p), 1)), 0, idx

        with patch.object(fh4, "decode", decode):
            return list(ff.collect("Platform", self.model, 2, self.body, 0))

    def test_closed_trim_requires_direct_votes_and_opposite_source_winding(self):
        paint, trim = self.closed_return()
        self.assertEqual(trim.triangles.tolist(), [[3, 4, 5]])
        self.assertEqual(trim.colour, paint.colour)
        votes = {(id(s), 0): (0, 0) for s in self.body.subsections}
        self.assertEqual(trim.owner(votes), (0, 0))
        for sub in self.body.subsections:
            self.assertIsNone(trim.owner(votes | {(id(sub), 0): (18, 22)}))
        # Also veto an omitted face on the anchor's otherwise open edge.
        for extra in ([1, 3, 4], [3, 1, 4], [0, 2, 4]):
            with self.subTest(extra=extra):
                self.assertEqual(len(self.closed_return(extra)), 1)

    def test_every_piece_must_be_closed_and_independently_attached(self):
        # Two trim pieces meet each other and each touches the original
        # paint-backed return. Neither can borrow the other's trim vote.
        pieces = [(None, edges) for edges in [[(0, 1), (1, 2)], [(1, 0), (0, 3), (3, 1)], [(2, 1), (1, 3), (3, 2)]]]
        contacts = {i: [object()] for i in range(3)}
        self.assertEqual(list(ff._closed_trim(pieces, contacts, {0})), [([1, 2], {0})])
        self.assertEqual(list(ff._closed_trim(pieces, {0: [1], 1: [1]}, {0})), [])
        pieces[2][1].append((3, 4))
        self.assertEqual(list(ff._closed_trim(pieces, contacts, {0})), [])

    def bumper(self, *, extra=None, first=0, frame="frame", variant="bumperR_a_LODS0", paint="bumperR_a_LODS0"):
        self.mesh.name = "bumperR_a_LODS0"
        self.body.name = "bumperRa"
        self.model.meshes = [self.mesh]
        self.model.materials = [self.mat]
        for name in ("carpaint", frame):
            self.model.meshes.append(Obj(**(vars(self.mesh) | {"material_id": len(self.model.materials)})))
            self.model.materials.append(Obj(name=name, params=self.mat.params))
        self.model.meshes[1].name = paint
        self.mesh.name = variant
        draws = [[0, 1, 2], [1, 0, 3], [2, 1, 3, 0, 2, 3]]
        if extra:
            self.model.meshes.append(Obj(**(vars(self.mesh) | {"name": "trunkbay_a_LODS0"})))
            draws.append(extra)

        def decode(model, mesh):
            return self.xyz, np.tile([0, 0, 1], (4, 1)), 0, np.array(draws[model.meshes.index(mesh)])

        with patch.object(fh4, "decode", decode):
            return list(ff.collect("BumperR", self.model, 2, self.body, first))

    def test_bumper_needs_closed_paint_contacts_in_this_attachment(self):
        self.assertEqual(self.bumper(), [])
        self.skin([2, 1, 3], "dsf_trim_art")
        self.skin([0, 2, 3], "dsf_trim_art")
        (piece,) = self.bumper()
        self.assertEqual(piece.required_role, 36)
        self.assertEqual(len(piece.contacts), 3)
        self.assertEqual(self.bumper(first=1), [])
        self.assertEqual(len(self.bumper(paint="bumperREmboss_a_LODS0|bumperR_a_LODS0")), 1)
        self.assertEqual(self.bumper(paint="trunkbay_a_LODS0"), [])
        self.assertEqual(self.bumper(frame="painted_metal_RGH"), [])
        for variant in ("bumperR_b_LODS0", "bumperR_a_LODS0|other", "bumperF_a_LODS0"):
            self.assertEqual(self.bumper(variant=variant), [])
        for extra in ([2, 0, 3], [0, 2, 3]):
            self.assertEqual(self.bumper(extra=extra), [])
        self.body.subsections[0].material = "dsf_trim_art"
        self.assertEqual(self.bumper(), [])
        self.body.name = "body"
        self.assertEqual(self.collect(kind="BumperR"), [])

    def test_read_parts_keeps_bumper_section_and_attachment_start_separate(self):
        scene = Obj(part_wheels=Obj(models=[]))
        empty = Obj(meshes=[])
        parts = [(k, empty, 2, 0, False) for k in ("BumperR", "Platform", "Fenders", "BumperF")]
        rear = Obj(subsections=[1, 2])
        front = Obj(subsections=[1, 2, 3])
        for section in (None, rear):
            sections = {"body": self.body}
            if section:
                sections["bumperRa"] = section
                sections["bumperFa"] = front
            with patch.object(fh4, "models", return_value=parts), patch.object(ff, "collect", return_value=[]) as get:
                fh4.read_parts(
                    None, scene, (0, 1), None, Mock(), sections, {}, {}, has_clips=False, hidden=(), inputs={}
                )
            self.assertEqual(get.call_args_list[0].args[3:], (section, 2 if section else 0))
            for call in get.call_args_list[1:3]:
                self.assertEqual(call.args[3:], (self.body, 1))
            self.assertEqual(get.call_args_list[3].args[3:], (front, 3) if section else (None, 0))

    def test_closed_bumper_requires_both_paint_and_frame_without_chrome(self):
        self.skin([2, 1, 3])
        self.skin([0, 2, 3])
        self.assertEqual(self.bumper(frame="carpaint"), [])
        self.body.subsections[-1].material = "chrome"
        self.body.subsections[1].material = "dsf_trim_art"
        self.assertEqual(self.bumper(), [])

    def split_bumper(self, *, extra=None, open_edge=False, frame="frame", wrong_side=False, subdivide=False):
        # The triangles on either side of (1, 2) use different indices
        # and normals. (0, 1) is interior to the first component.
        self.xyz = np.array(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, -1, 0), (-1, 0, 0), (1, 2, 0), (2, 1, 0), (1, -1, 0)]
        )
        xyz = np.vstack((self.xyz, self.xyz[[2, 1]]))
        lining = [0, 1, 2, 1, 0, 8, 9, 10, 3]
        if subdivide:
            xyz = np.vstack((xyz, [[0.5, 0.5, 0]] * 2))
            lining = [0, 1, 11, 0, 11, 2, 1, 0, 8, 9, 12, 3, 12, 10, 3]
        normals = np.tile([0, 0, 1], (len(xyz), 1))
        normals[9:] = (1, 0, 0)
        if subdivide:
            normals[11] = (0, 0, 1)
        paint = [8, 0, 4, 1, 8, 4, 3, 1, 7]
        trim = [0, 2, 5, 2, 3, 6]
        if open_edge:
            paint = paint[3:]
        if wrong_side:
            paint.extend(trim[3:])
            trim = trim[:3]
        self.sections = {}
        self.skin(paint)
        self.skin(trim, "dsf_trim_art")
        self.body = self.sections["body"]
        self.body.name = "bumperRa"
        self.mesh.name = "bumperR_a_LODS0"
        draws = [lining, paint, trim]
        self.model.materials = [
            self.mat,
            Obj(name="carpaint", params=self.mat.params),
            Obj(name=frame, params=self.mat.params),
        ]
        self.model.meshes = [Obj(**(vars(self.mesh) | {"material_id": i})) for i in range(3)]
        if extra:
            self.model.meshes.append(Obj(**(vars(self.mesh) | {"name": "trunkbay_a_LODS0"})))
            draws.append(extra)

        def decode(model, mesh):
            return xyz, normals, 0, np.array(draws[model.meshes.index(mesh)])

        with patch.object(fh4, "decode", decode):
            return list(ff.collect("BumperR", self.model, 2, self.body, 0))

    def test_split_bumper_keeps_indices_and_all_original_panel_votes(self):
        (piece,) = self.split_bumper()
        self.assertEqual(piece.triangles.tolist(), [[0, 1, 2], [1, 0, 8], [9, 10, 3]])
        np.testing.assert_array_equal(piece.positions[[2, 1]], piece.positions[[9, 10]])
        self.assertFalse(np.array_equal(piece.normals[2], piece.normals[9]))
        panel = self.rear_panel()
        votes = {(id(sub), i): panel.pair for sub, i in piece.contacts}
        self.assertEqual(len(votes), 5)
        self.check_damage_hook(piece, panel.pair, panel, votes=votes)
        for key in votes:
            self.check_damage_hook(piece, panel.pair, panel, accepted=False, votes=votes | {key: (0, 0)})

    def test_split_bumper_rejects_free_or_ambiguous_edges_and_accepts_split_materials(self):
        self.assertEqual(self.split_bumper(open_edge=True), [])
        (split_mat,) = self.split_bumper(wrong_side=True)
        self.assertEqual((split_mat.required_role, len(split_mat.contacts)), (36, 5))
        self.assertEqual(self.split_bumper(frame="painted_metal_RGH"), [])
        for a, b in [(1, 2), (0, 1), (2, 3)]:
            for edge in ([a, b, 4], [b, a, 4]):
                with self.subTest(edge=edge):
                    self.assertEqual(self.split_bumper(extra=edge), [])

    def test_multi_edge_split_keeps_both_normals_and_rejects_one_extra_incidence(self):
        (piece,) = self.split_bumper(subdivide=True)
        self.assertEqual((len(piece.triangles), len(piece.contacts)), (5, 5))
        np.testing.assert_array_equal(piece.positions[11], piece.positions[12])
        self.assertFalse(np.array_equal(piece.normals[11], piece.normals[12]))
        self.assertEqual(self.split_bumper(subdivide=True, extra=[2, 11, 4]), [])
        (split_mat,) = self.split_bumper(subdivide=True, wrong_side=True)
        self.assertEqual((len(split_mat.triangles), len(split_mat.contacts)), (5, 5))
        panel = self.rear_panel()
        votes = {(id(sub), i): panel.pair for sub, i in piece.contacts}
        votes[next(iter(votes))] = (0, 0)
        self.check_damage_hook(piece, panel.pair, panel, votes=votes, accepted=False)

    @staticmethod
    def bumper_groups(*seams, missing_frame=None):
        hits = [(Obj(material=name), 0) for name in ("body_fh4", "dsf_trim_art")]
        pieces = [(None, edges + [(i, -1), (-2, i)]) for i, edges in enumerate(seams)]
        contacts = {i: [None] * len(edges) + hits for i, edges in enumerate(seams)}
        if missing_frame is not None:
            contacts[missing_frame][-1] = hits[0]
        return list(ff._return_groups(pieces, contacts))

    def test_bumper_closes_chains_and_multi_edge_splits_as_a_whole(self):
        chain = [[(0, 1)], [(1, 0), (1, 2)], [(2, 1), (2, 3)], [(3, 2), (3, 4)], [(4, 3)]]
        self.assertEqual(self.bumper_groups(*chain), [[0, 1, 2, 3, 4]])
        self.assertEqual(self.bumper_groups(*chain, missing_frame=2), [[0, 1, 2, 3, 4]])
        self.assertEqual(self.bumper_groups(*chain[:-1]), [])
        left = [(i, i + 1) for i in range(15)]
        right = [(b, a) for a, b in left]
        self.assertEqual(self.bumper_groups(left, [], right), [[1], [0, 2]])
        self.assertEqual(self.bumper_groups(left, right[:-1]), [])
        self.assertEqual(self.bumper_groups(left, right[:-1] + [left[-1]]), [])

    def test_duplicate_seam_vetoes_the_entire_group_in_any_order(self):
        a, b, c = [(1, 2)], [(2, 1), (3, 4)], [(4, 3)]
        for bad in [(a, a, b, c), (a, b, c, a), (b, a, a, c), (a, b, b, c)]:
            # Sharing just vertex 4 doesn't tie a separate pair to the veto.
            self.assertEqual(self.bumper_groups(*bad, [(4, 5)], [(5, 4)]), [[4, 5]])

    def test_point_touching_islands_cannot_share_paint_or_frame(self):
        paint, frame = "paint", "frame"
        required = {paint, frame}
        edges = ff._edges((0, 1, 2)) + ff._edges((0, 3, 4))
        hits = {(0, 1): paint, (0, 3): frame}
        self.assertFalse(ff._anchored_islands(edges, hits, required))
        hits[1, 2] = frame
        self.assertFalse(ff._anchored_islands(edges, hits, required))
        hits[3, 4] = paint
        self.assertTrue(ff._anchored_islands(edges, hits, required))

    def front_return(
        self,
        *,
        kind="BumperF",
        joint="split",
        start="carpaint",
        end="frame",
        cap="rubbertrim",
        cap_pass=0x11,
        cap_name=None,
        extra=None,
        first=0,
    ):
        # The two source triangles have opposite edges at (1, 2), unless
        # they meet only at 0. Index 4 duplicates 1 with a different normal.
        self.xyz = np.array([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 1, 0), (1, 0, 0), (1, 1, 0), (0, 0, 1)])
        normals = np.tile([0, 0, 1], (len(self.xyz), 1))
        normals[4] = (1, 0, 0)
        other = {"split": 3, "internal": 2, "point": 0}[joint]
        paint = [1, 0, 6, 0, 2, 6]
        frame = [5, 4, 6]
        if joint == "point":
            # Put the second triangle entirely on the opposite side of 0.
            self.xyz[4:6] *= -1
            paint.extend([2, 1, 6])
            frame.extend([4, 0, 6])
        draws = [[0, 1, 2, other, 4, 5], paint, frame, [other, 5, 6]]
        materials = ["backfacingGeo", start, end, cap]
        if extra:
            draws.append(extra)
            materials.append("backfacingGeo")
        self.sections = {}
        self.model.meshes = []
        self.model.materials = []
        for i, name in enumerate(materials):
            overrides = {"name": kind + "_a_LODS0", "material_id": i}
            if i == 3:
                overrides["render_pass"] = cap_pass
                if cap_name:
                    overrides["name"] = cap_name
            mesh = Obj(**(vars(self.mesh) | overrides))
            self.model.meshes.append(mesh)
            self.model.materials.append(Obj(name=name, params=self.mat.params))
            if i in (1, 2, 3):
                self.skin(draws[i], "body_fh4" if name == "carpaint" else "dsf_trim_art")
        self.body = self.sections["body"]
        if kind in ff.BUMPER_ROLES:
            self.body.name = fh4.PANELS[kind.casefold()]

        def decode(model, mesh):
            return self.xyz, normals, 0, np.array(draws[model.meshes.index(mesh)])

        with patch.object(fh4, "decode", decode):
            return list(ff.collect(kind, self.model, 2, self.body, first))

    def test_front_structure_keeps_paint_once_and_requires_all_three_materials(self):
        paint, trim = self.front_return(kind="Fenders", cap="undercarriage_001")
        self.assertIsNone(paint.required_role)
        self.assertEqual(paint.triangles.tolist(), [[0, 1, 2]])
        self.assertEqual(trim.required_role, 37)
        self.assertEqual(trim.triangles.tolist(), [[3, 4, 5]])
        self.assertEqual(len(trim.contacts), 4)
        for kwargs in ({"cap": "frame"}, {"cap": "rubbertrim"}, {"end": "undercarriage"}, {"extra": [1, 2, 6]}):
            (original,) = self.front_return(kind="Fenders", **({"cap": "undercarriage"} | kwargs))
            self.assertEqual(original.triangles.tolist(), paint.triangles.tolist())
        self.assertEqual(self.front_return(kind="Fenders", joint="point", cap="undercarriage"), [])
        self.assertEqual(self.front_return(kind="Fenders", first=1, cap="undercarriage"), [])

    def test_front_structure_requires_the_original_paint_and_trim_owners(self):
        _, piece = self.front_return(kind="fenders", cap="undercarriage")
        pair = (0, 12)
        panel = Obj(role=37, records=[])
        votes = {(id(sub), i): pair for sub, i in piece.contacts}
        self.check_damage_hook(piece, pair, panel, votes=votes)
        for key in votes:
            self.check_damage_hook(piece, pair, panel, votes=votes | {key: (0, 0)}, accepted=False)
            self.check_damage_hook(
                piece, pair, panel, votes={k: v for k, v in votes.items() if k != key}, accepted=False
            )
        for role in (33, 34, 38):
            self.check_damage_hook(piece, pair, Obj(role=role, records=[]), votes=votes, accepted=False)

    def test_front_return_needs_a_whole_edge_between_paint_and_frame(self):
        for kind, expected_role in (("BumperF", 35), ("BumperR", 36)):
            with self.subTest(kind=kind):
                for cap in ("rubbertrim", "undercarriage", "metalPainted_001", "blkplastic_mgl"):
                    (piece,) = self.front_return(kind=kind, cap=cap)
                    self.assertEqual((piece.required_role, len(piece.contacts)), (expected_role, 4))
                self.assertEqual(self.front_return(kind=kind, joint="point"), [])
                self.assertEqual(self.front_return(kind=kind, end="rubbertrim"), [])
                self.assertEqual(self.front_return(kind=kind, end="undercarriage"), [])
                # Both materials on the second piece cannot supply the first.
                self.assertEqual(self.front_return(kind=kind, start="rubbertrim", cap="carpaint"), [])
                self.assertEqual(self.front_return(kind=kind, start="undercarriage", cap="carpaint"), [])
                # Non-opaque trim (e.g. alpha cutout badge/screw) and other parts stay excluded.
                self.assertEqual(self.front_return(kind=kind, cap="metalPainted_001", cap_pass=0x38), [])
                self.assertEqual(self.front_return(kind=kind, cap="undercarriage", cap_name="trunkbay_a_LODS0"), [])
                self.assertEqual(self.front_return(kind=kind, cap="chrome"), [])
                self.assertEqual(self.front_return(kind=kind, cap="turn_signal"), [])
                self.assertEqual(self.front_return(kind=kind, first=1), [])
                self.assertEqual(self.front_return(kind=kind, extra=[2, 1, 6]), [])

    def test_rear_return_requires_independent_role_36_including_opaque_trim_contact(self):
        (piece,) = self.front_return(kind="BumperR", cap="undercarriage_001")
        panel = self.rear_panel()
        votes = {(id(sub), i): panel.pair for sub, i in piece.contacts}
        self.check_damage_hook(piece, panel.pair, panel, votes=votes)
        for key in votes:
            self.check_damage_hook(piece, panel.pair, panel, votes=votes | {key: (0, 0)}, accepted=False)

    def test_front_internal_reverse_edge_keeps_duplicate_indices_and_normals(self):
        (piece,) = self.front_return(joint="internal")
        self.assertEqual(piece.triangles.tolist(), [[0, 1, 2], [2, 4, 5]])
        np.testing.assert_array_equal(piece.positions[1], piece.positions[4])
        self.assertFalse(np.array_equal(piece.normals[1], piece.normals[4]))
        self.assertEqual(self.front_return(joint="internal", extra=[1, 2, 6]), [])

    def test_front_return_requires_independent_role_35_including_rubber_contact(self):
        (piece,) = self.front_return()
        pair = (15, 18)
        panel = Panel(pair, [Obj(slot=15, model=18, hinge=11, body=14, role=35)], 13, 35)
        votes = {(id(sub), i): pair for sub, i in piece.contacts}
        self.check_damage_hook(piece, pair, panel, votes=votes)
        for key in votes:
            self.check_damage_hook(piece, pair, panel, votes=votes | {key: (0, 0)}, accepted=False)
        with patch.object(panel.record, "hinge", -1):
            self.check_damage_hook(piece, pair, panel, votes=votes, accepted=False)
        for role in (37, 38):
            self.check_damage_hook(piece, pair, Obj(role=role, records=[]), votes=votes, accepted=False)
        rear = self.rear_panel()
        self.check_damage_hook(piece, rear.pair, rear, votes=dict.fromkeys(votes, rear.pair), accepted=False)

    @staticmethod
    def rear_panel():
        return Panel((22, 26), [Obj(slot=22, model=26, hinge=19, body=23, role=36)], 2, 36)

    def test_bumper_rejects_another_role_36_hidden_by_pair_grouping(self):
        p = self.rear_panel()
        other = Panel((9, 10), [Obj(role=35), Obj(role=36)], 4, 35)
        panels = {p.pair: p, other.pair: other}
        self.assertIsNone(ff.bumper_panel(panels, 36))
        other.records[1].role = 35
        self.assertEqual(ff.bumper_panel(panels, 36), p.pair)
        for model in (0, -1):
            p.record.model = model
            p.pair = (22, model)
            self.assertIsNone(ff.bumper_panel({p.pair: p}, 36))

    def test_rear_bumper_requires_one_independent_transform_and_part(self):
        p = self.rear_panel()
        panels = {p.pair: p}
        self.assertEqual(ff.bumper_panel(panels, 36), p.pair)
        for attr, value in [("slot", 0), ("body", -1), ("hinge", -1), ("model", 27)]:
            with patch.object(p.record, attr, value):
                self.assertIsNone(ff.bumper_panel(panels, 36))
        for attr, value in [("part", None), ("part", 0), ("records", p.records * 2)]:
            with patch.object(p, attr, value):
                self.assertIsNone(ff.bumper_panel(panels, 36))
        for pair, part, role in [((22, 9), 1, 35), ((9, 26), 1, 35), ((9, 9), 2, 35), ((9, 9), 1, 36)]:
            self.assertIsNone(ff.bumper_panel(panels | {pair: Panel(pair, [], part, role)}, 36))

    def test_damage_hook_appends_after_original_box_without_recording_another(self):
        _, trim = self.closed_return()
        self.check_damage_hook(trim, (0, 0), Obj(role=38, records=[]))

    def test_bumper_uses_original_panel_and_never_falls_back_to_chassis(self):
        self.skin([2, 1, 3], "dsf_trim_art")
        self.skin([0, 2, 3], "dsf_trim_art")
        (piece,) = self.bumper()
        panel = self.rear_panel()
        self.check_damage_hook(piece, panel.pair, panel)
        self.check_damage_hook(piece, (0, 0), Obj(role=38, records=[]), accepted=False)
        with patch.object(panel.record, "hinge", -1):
            self.check_damage_hook(piece, panel.pair, panel, accepted=False)

    def test_bumper_needs_drawn_owner_with_body_and_unanimous_contacts(self):
        self.skin([2, 1, 3], "dsf_trim_art")
        self.skin([0, 2, 3], "dsf_trim_art")
        (piece,) = self.bumper()
        panel = self.rear_panel()
        pair = panel.pair
        child = Obj(groups={pair: object()}, owners={pair: (0, 0)})
        self.check_damage_hook(piece, pair, panel, accepted=False, independent=child)
        self.check_damage_hook(piece, pair, panel, accepted=False, drawn=False)
        votes = {(id(sub), i): pair for sub, i in piece.contacts}
        for key in votes:
            self.check_damage_hook(piece, pair, panel, accepted=False, votes=votes | {key: (0, 0)})
            self.check_damage_hook(
                piece, pair, panel, accepted=False, votes={k: v for k, v in votes.items() if k != key}
            )

    def check_damage_hook(self, trim, pair, panel, *, accepted=True, independent=None, drawn=True, votes=None):
        sections = [self.body]
        plan = object.__new__(DamagePlan)
        plan.car = Obj(scene=Obj(exterior_backing=[trim]))
        plan.panels = {pair: panel}
        plan.independent = independent
        plan.place = Placement(0, 0)
        plan.assignment = Mock(
            return_value=votes if votes is not None else {(id(s), 0): pair for s in self.body.subsections}
        )
        plan._members = {(id(sections), 1): {pair: {id(self.body)}}}
        plan._boxes_lod = 1
        plan._group_sub_tris = Mock(return_value=({}, {}))
        plan._seam_map = plan._pin_map = Mock(return_value={})
        plan._seam_written, plan.report, plan.drawn = set(), {}, set()
        original = object()
        plan.f2d = Obj(add_geometry=Mock(return_value=[original] if drawn else []))
        plan._finish = Mock(return_value="original points")
        plan._record_box = Mock()
        mat = b"material"
        builder = Builder(b"test", layout={mat: (32, 0)})
        atlas = object.__new__(dsf_materials.Texturing)
        atlas.lift, atlas.tone, atlas.solids, atlas.size = {}, {}, {("swatch", 15, 15, 15, 0): (8, 8)}, (256, 256)
        textures = Obj(texturing=atlas, installed=Obj(materials={dsf_materials.CHASSIS: mat}))
        result = plan._geometry(builder, sections, 1, None, record_box=True, textures=textures, glass_rect=None)
        plan._record_box.assert_called_once_with(pair, "original points")
        if not accepted:
            self.assertEqual(result, {pair: [original]} if drawn else {})
            self.assertEqual(builder.subs, [])
            return
        self.assertEqual(result[pair], [original, builder.subs[0]])
        plan._finish.assert_called_with(builder, [builder.subs[0]], pair, None, record_box=False)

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
        self.assertEqual(draw({owner: 36}), [])
        self.assertEqual(builder.subs, [])
        ((pair, drawn),) = draw({owner: 33})
        self.assertEqual((pair, drawn.index_count), (owner, 6))
        self.assertEqual(struct.unpack_from("<2e", builder.buffers[32], 8), atlas.solid_uv(key))
        self.assertEqual(len(self.body.subsections), 1)
        self.mesh.name = "body_a_LODS0"
        (piece,) = self.collect(kind="Platform")
        self.assertEqual(draw({owner: 33}), [])
        self.assertEqual(draw({owner: 36}), [])
        self.assertEqual(len(draw({owner: 38})), 1)
