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
        # paint-backed return. An unclosed seam or missing contact vetoes both.
        pieces = [(None, edges) for edges in [[(0, 1), (1, 2)], [(1, 0), (0, 3), (3, 1)], [(2, 1), (1, 3), (3, 2)]]]
        hit = (Obj(material="dsf_trim_art"), 0)
        contacts = {0: [None, None], 1: [None, hit, None], 2: [None, None, hit]}
        self.assertEqual(list(ff._closed_trim(pieces, contacts, {0})), [([1, 2], {0})])
        self.assertEqual(list(ff._closed_trim(pieces, {0: [None, None], 1: [None, hit, None]}, {0})), [])
        pieces[2][1].append((3, 4))
        contacts[2].append(None)
        self.assertEqual(list(ff._closed_trim(pieces, contacts, {0})), [])

    def test_platform_closed_trim_bridges_and_multi_hop_chains(self):
        # Piece 0 (painted) -> Piece 1 (0-contact seam-only bridge) -> Piece 2 (2-hop trim).
        pieces = [
            (None, [(0, 1), (1, 9)]),
            (None, [(1, 0), (0, 2), (2, 1)]),
            (None, [(2, 0), (1, 2), (0, 3), (3, 1)]),
        ]
        hit = (Obj(material="chrome"), 0)
        contacts = {0: [None, (Obj(material="body_fh4"), 0)], 1: [None, None, None], 2: [None, None, hit, hit]}
        self.assertEqual(list(ff._closed_trim(pieces, contacts, {0})), [([1, 2], {0})])
        # A free edge anywhere in the chain vetoes the whole group.
        self.assertEqual(list(ff._closed_trim(pieces, contacts | {2: [None, None, hit, None]}, {0})), [])
        # A closed trim-only loop with no painted anchor is rejected.
        self.assertEqual(list(ff._closed_trim(pieces, contacts, set())), [])
        # A duplicate directed seam edge vetoes the whole group.
        dup_pieces = [*pieces, (None, [(1, 0)])]
        self.assertEqual(list(ff._closed_trim(dup_pieces, contacts | {3: [None]}, {0})), [])

    def test_platform_collect_seam_enclosed_bridge_and_multi_hop_chain(self):
        # End-to-end Platform: P0 (painted) -> P1 (0-contact bridge) -> P2 (2-hop chrome trim).
        self.mesh.name = "body_a_LODS0"
        pts = np.array(
            [
                (0, 0, 0),
                (1, 0, 0),
                (0, 1, 0),
                (1, 1, 0),
                (2, 1, 0),
                (0, -1, 0),
                (2, 0, 0),
                (1, 2, 0),
            ],
            float,
        )
        # Split indices so P0=(0,1,2) painted, P1=(2,1,3) 0-contact bridge,
        # P2=(1,4,3) 2-hop chrome trim, P3=(3,4,2) 2-hop trim.
        # Edges of P1=(2,1,3): (2,1)->P0, (1,3)->P2, (3,2)->P3 (0 external edges!).
        backing_xyz = pts[[0, 1, 2, 2, 1, 3, 1, 4, 3, 3, 4, 2]]
        backing_idx = np.arange(12)
        self.xyz = pts
        self.sections = {}
        self.skin([1, 0, 5], "body_fh4")  # opposes P0 (0,1)
        self.skin([4, 1, 6], "chrome")  # opposes P2 (1,4)
        self.skin([2, 4, 7], "dsf_trim_art")  # opposes P3 (4,2)
        self.body = self.sections["body"]
        # Note: P2=(1,4,3) has (1,4)->chrome, (4,3)->P3(3,4), (3,1)->P1(1,3).
        # P3=(3,4,2) has (3,4)->P2(4,3), (4,2)->trim, (2,3)->P1(3,2).
        # P1=(2,1,3) has 0 direct skin contacts: (2,1)->P0, (1,3)->P2, (3,2)->P3!
        skin_idx = np.array([1, 0, 5, 4, 1, 6, 2, 4, 7])
        draws = [(backing_xyz, backing_idx), (pts, skin_idx)]
        self.model.meshes = [self.mesh, Obj(**(vars(self.mesh) | {"name": "bodyTrim_a_LODS0"}))]

        def decode(model, mesh):
            p, idx = draws[model.meshes.index(mesh)]
            return p, np.tile([0, 0, 1], (len(p), 1)), 0, idx

        with patch.object(fh4, "decode", decode):
            paint_b, trim_b = list(ff.collect("Platform", self.model, 2, self.body, 0))
        self.assertEqual(paint_b.triangles.tolist(), [[0, 1, 2]])
        self.assertEqual(trim_b.triangles.tolist(), [[3, 4, 5], [6, 7, 8], [9, 10, 11]])
        self.assertEqual(trim_b.required_role, 38)
        votes = {(id(s), 0): (0, 0) for s in self.body.subsections}
        self.assertEqual(trim_b.owner(votes), (0, 0))
        for sub in self.body.subsections:
            self.assertIsNone(trim_b.owner(votes | {(id(sub), 0): (18, 22)}))
        # An extra omitted face on the 0-contact bridge vetoes the entire group.
        self.model.meshes.append(Obj(**(vars(self.mesh) | {"name": "hood_a_LODS0"})))
        draws.append((pts, np.array([1, 3, 6])))
        with patch.object(fh4, "decode", decode):
            self.assertEqual(len(list(ff.collect("Platform", self.model, 2, self.body, 0))), 1)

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
            with (
                patch.object(fh4.parts, "models", return_value=parts),
                patch.object(ff, "collect", return_value=[]) as get,
            ):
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

    def test_fender_draw_keeps_paint_once_before_slot_collapse(self):
        # Exercise the two outputs of collect together. The paint-only piece
        # votes on the closed return even when it still draws on another panel.
        paint, trim = self.front_return(kind="Fenders", cap="undercarriage_001")
        front, chassis, wing = (0, 12), (0, 0), (0, 16)
        roles = {front: 37, chassis: 38, wing: 33}
        votes = {(id(sub), k): front for sub, k in trim.contacts}
        paint_keys = [(id(sub), k) for sub, k in paint.contacts]

        def counts(assign, panels):
            builder = Builder(b"test", layout={b"material": (32, 0)})
            draws = ff.draw(
                [paint, trim], 1, [self.body], assign, builder, Placement(0, 0), self.backing_textures(), panels
            )
            return [(pair, sub.index_count) for pair, sub in draws]

        self.assertEqual(counts(votes, roles), [(front, 6)])
        self.assertEqual(counts(votes, {chassis: 38}), [])
        for other in (chassis, wing):
            with self.subTest(other=other):
                self.assertEqual(counts(votes | dict.fromkeys(paint_keys, other), roles), [(other, 3)])
                self.assertEqual(counts(dict.fromkeys(votes, other), roles), [(other, 3)])
                for key in votes.keys() - set(paint_keys):
                    self.assertEqual(counts(votes | {key: other}, roles), [(front, 3)])
        # Even two drawn front structures cannot share a return across models.
        second = (0, 13)
        self.assertEqual(counts(votes | dict.fromkeys(paint_keys, second), roles | {second: 37}), [(second, 3)])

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

    @staticmethod
    def backing_textures():
        atlas = object.__new__(dsf_materials.Texturing)
        atlas.lift, atlas.tone, atlas.solids, atlas.size = {}, {}, {("swatch", 15, 15, 15, 0): (8, 8)}, (256, 256)
        return Obj(texturing=atlas, installed=Obj(materials={dsf_materials.CHASSIS: b"material"}))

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
        builder = Builder(b"test", layout={b"material": (32, 0)})
        textures = self.backing_textures()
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

    def bridge_return(self, *, kind="Fenders", end="frame", cap="undercarriage", extra=None, unanchored_ext=False):
        # Three split pieces: P0 (paint), P1 (0-external-edge seam-enclosed bridge),
        # P2 (frame), P3 (cap/undercarriage). P1 meets P0, P2, P3 on all 3 edges.
        pts = np.array(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (2, 1, 0), (0, -1, 0), (2, 0, 0), (1, 2, 0)],
            float,
        )
        # P0=(0,1,2) paint on (0,1),(2,0), seam (1,2) with P1
        # P1=(2,1,3) 0-contact bridge: (2,1)->P0, (1,3)->P2, (3,2)->P3
        # P2=(1,4,3) frame on (1,4), seam (4,3)->P3, seam (3,1)->P1
        # P3=(3,4,2) cap on (4,2), seam (3,4)->P2, seam (2,3)->P1
        backing_xyz = pts[[0, 1, 2, 2, 1, 3, 1, 4, 3, 3, 4, 2]]
        backing_idx = np.arange(12)
        normals = np.tile([0, 0, 1], (len(backing_xyz), 1))
        normals[3:6] = (1, 0, 0)
        paint_idx = [1, 0, 5, 0, 2, 5]
        frame_idx = [4, 1, 6]
        cap_idx = [2, 4, 7]
        if unanchored_ext:
            # Move frame contact to P3 and put opaque non-anchor rubbertrim on P2.
            # P2 now has an external edge with no direct anchor -> must be rejected.
            cap_mat, frame_mat = "frame", "rubbertrim"
        else:
            cap_mat, frame_mat = cap, end
        self.xyz = pts
        self.sections = {}
        self.model.meshes = []
        self.model.materials = []
        specs = [
            ("backfacingGeo", backing_xyz, backing_idx, None),
            ("carpaint", pts, np.array(paint_idx), "body_fh4"),
            (frame_mat, pts, np.array(frame_idx), "body_fh4" if frame_mat == "carpaint" else "dsf_trim_art"),
            (cap_mat, pts, np.array(cap_idx), "body_fh4" if cap_mat == "carpaint" else "dsf_trim_art"),
        ]
        if extra is not None:
            specs.append(("backfacingGeo", pts, np.array(extra), None))
        draws = []
        for i, (mname, p, idx, tech) in enumerate(specs):
            mesh = Obj(**(vars(self.mesh) | {"name": kind + "_a_LODS0", "material_id": i}))
            self.model.meshes.append(mesh)
            self.model.materials.append(Obj(name=mname, params=self.mat.params))
            draws.append((p, idx))
            if tech is not None:
                self.skin(idx.tolist(), tech)
        self.body = self.sections["body"]
        if kind in ff.BUMPER_ROLES:
            self.body.name = fh4.PANELS[kind.casefold()]

        def decode(model, mesh):
            p, idx = draws[model.meshes.index(mesh)]
            n = normals if len(p) == len(normals) else np.tile([0, 0, 1], (len(p), 1))
            return p, n, 0, idx

        with patch.object(fh4, "decode", decode):
            return list(ff.collect(kind, self.model, 2, self.body, 0))

    def test_closed_returns_accepts_zero_external_edge_seam_enclosed_bridge(self):
        # Fenders: P0 drawn as paint-only; P1 (0-contact bridge) + P2 + P3 close on role 37.
        paint_b, ret_b = self.bridge_return(kind="Fenders", cap="undercarriage")
        self.assertEqual(paint_b.triangles.tolist(), [[0, 1, 2]])
        self.assertEqual(ret_b.required_role, 37)
        self.assertEqual(ret_b.triangles.tolist(), [[3, 4, 5], [6, 7, 8], [9, 10, 11]])
        self.assertEqual(len(ret_b.contacts), 4)
        # Extra incidence on the bridge vetoes the return (only P0 paint remains).
        (only_paint,) = self.bridge_return(kind="Fenders", cap="undercarriage", extra=[1, 3, 6])
        self.assertEqual(only_paint.triangles.tolist(), [[0, 1, 2]])
        # BumperF: 0-contact bridge accepted alongside paint + frame.
        (bumper_b,) = self.bridge_return(kind="BumperF", cap="frame")
        self.assertEqual(bumper_b.required_role, 35)
        self.assertEqual(len(bumper_b.triangles), 4)
        # A piece WITH external boundary edges still requires its own direct anchor
        # (opaque non-anchor rubbertrim alone on P3 or P2 cannot anchor that piece).
        self.assertEqual(self.bridge_return(kind="BumperF", cap="rubbertrim"), [])
        self.assertEqual(self.bridge_return(kind="BumperF", cap="rubbertrim", unanchored_ext=True), [])
        # Paint-only group with 0-contact bridge (no frame) stays rejected.
        self.assertEqual(self.bridge_return(kind="BumperR", end="carpaint", cap="carpaint"), [])

    def t_junction_bumper(self, *, extra_mid_edge=False, second_path=False, half_mat="carpaint", half_pass=0x11):
        # Single backing triangle (0, 1, 2):
        # - (1, 2) meets frame directly
        # - (2, 0) meets carpaint directly
        # - (0, 1) has NO direct reverse edge; instead carpaint has a 2-hop unpaired path (1 -> 3 -> 0)
        pts = np.array([(0, 0, 0), (2, 0, 0), (1, 1, 0), (1, -0.05, 0), (2, -1, 0), (0, -1, 0), (2, 1, 0), (0, 1, 0)])
        if second_path:
            pts = np.vstack((pts, [(1, -0.2, 0)]))
        backing = [0, 1, 2]
        # Skin triangles:
        #   paint1: (1, 3, 4) -> edge (1, 3) unpaired; close (3, 4) and (4, 1) with dummy paint tris?
        # Wait: in _t_junction_bridges, ONLY (1, 3) and (3, 0) need to be unpaired at mid=3!
        # Let's make a closed skin loop around mid=3 so unpaired_deg(3) == (1, 1):
        #   tri A: (1, 3, 4) and tri B: (3, 0, 4) share internal edge (3, 4)/(4, 3)!
        #   Then at vertex 3:
        #     edges incident to 3: (1, 3), (3, 4), (4, 3), (3, 0).
        #     (3, 4) and (4, 3) pair each other!
        #     So the ONLY unpaired edges at 3 are (1, 3) in and (3, 0) out -> unpaired_deg(3) == (1, 1)!
        paint_main = [0, 2, 7, 1, 3, 4]
        paint_half2 = [3, 0, 4]
        frame = [2, 1, 6]
        if extra_mid_edge:
            # Add an extra unpaired edge leaving vertex 3 so unpaired_deg(3) != (1, 1).
            paint_main.extend([3, 5, 6])
        if second_path:
            # Add a second 2-hop path (1 -> 8 -> 0) with unpaired_deg(8) == (1, 1).
            paint_main.extend([1, 8, 5, 8, 0, 5])
        self.xyz = pts
        self.sections = {}
        self.model.meshes = []
        self.model.materials = []
        draws = [
            ("backfacingGeo", backing, None, 0x11),
            ("carpaint", paint_main, "body_fh4", 0x11),
            (half_mat, paint_half2, "body_fh4" if half_mat == "carpaint" else half_mat, half_pass),
            ("frame", frame, "dsf_trim_art", 0x11),
        ]
        for i, (mname, idx, tech, rpass) in enumerate(draws):
            mesh = Obj(**(vars(self.mesh) | {"name": "bumperR_a_LODS0", "material_id": i, "render_pass": rpass}))
            self.model.meshes.append(mesh)
            self.model.materials.append(Obj(name=mname, params=self.mat.params))
            if tech is not None:
                self.skin(idx, "dsf_trim_art" if tech == "metalPainted_001" else tech)
        self.body = self.sections["body"]
        self.body.name = "bumperRa"

        def decode(model, mesh):
            idx = draws[model.meshes.index(mesh)][1]
            return pts, np.tile([0, 0, 1], (len(pts), 1)), 0, np.array(idx)

        with patch.object(fh4, "decode", decode):
            return list(ff.collect("BumperR", self.model, 2, self.body, 0))

    def test_t_junction_2hop_bridge_resolves_unique_path_and_votes_both_skin_tris(self):
        (piece,) = self.t_junction_bumper()
        self.assertEqual(piece.required_role, 36)
        # Original backing triangle kept unmodified (no synthetic subdivision).
        self.assertEqual(piece.triangles.tolist(), [[0, 1, 2]])
        # 2 direct contacts (paint + frame) + 2 skin triangles from the 2-hop bridge = 4 votes.
        self.assertEqual(len(piece.contacts), 4)
        panel = self.rear_panel()
        votes = {(id(sub), k): panel.pair for sub, k in piece.contacts}
        self.assertEqual(len(votes), 4)
        self.check_damage_hook(piece, panel.pair, panel, votes=votes)
        # Changing ANY of the 4 skin triangles (including either 2-hop half) vetoes ownership.
        for key in votes:
            self.check_damage_hook(piece, panel.pair, panel, votes=votes | {key: (0, 0)}, accepted=False)
        # Ambiguous multi-path or extra unpaired degree at mid is rejected.
        self.assertEqual(self.t_junction_bumper(second_path=True), [])
        self.assertEqual(self.t_junction_bumper(extra_mid_edge=True), [])
        # Disallowed material or non-opaque pass on a 2-hop half is rejected.
        self.assertEqual(self.t_junction_bumper(half_mat="chrome"), [])
        self.assertEqual(self.t_junction_bumper(half_mat="metalPainted_001", half_pass=0x38), [])

    def free_fender_screen(
        self,
        *,
        kind="Fenders",
        split=False,
        one_sided=False,
        outside_shell=False,
        extra=None,
        touch_skin=False,
        shell_pass=0x11,
        pierce_shell=False,
        pierce_pass=0x11,
    ):
        # Fender shell AABB: x in [-1, 1], y in [0, 1], z in [-2, -1].
        shell_pts = np.array(
            [(-1.0, 0.0, -2.0), (1.0, 0.0, -2.0), (1.0, 1.0, -1.0), (-1.0, 1.0, -1.0)],
            float,
        )
        shell_idx = [0, 1, 2, 0, 2, 3]
        x0, x1 = (0.1, 0.6) if one_sided else (-0.6, 0.6)
        z_front = -2.05 if outside_shell else -1.9
        if split:
            # Two split pieces sharing exact reversed seam along x=0 with distinct normals.
            scr_pts = np.array(
                [
                    (x0, 0.2, z_front),
                    (0.0, 0.2, z_front),
                    (0.0, 0.5, z_front),
                    (0.0, 0.2, z_front),
                    (x1, 0.2, z_front),
                    (0.0, 0.5, z_front),
                ],
                float,
            )
            scr_idx = [0, 1, 2, 3, 4, 5]
            scr_nrm = np.tile([0.0, 0.0, -1.0], (6, 1))
            scr_nrm[3:] = (0.1, 0.0, -0.995)
        else:
            scr_pts = np.array([(x0, 0.2, z_front), (x1, 0.2, z_front), (0.0, 0.5, z_front)], float)
            scr_idx = [0, 1, 2]
            scr_nrm = np.tile([0.0, 0.0, -1.0], (3, 1))

        self.sections = {}
        self.xyz = shell_pts
        self.skin(shell_idx, "body_fh4")
        if touch_skin:
            # Add an opposing skin triangle on the screen's edge (1, 0) in non-backfacingGeo.
            extra_skin = np.array([scr_pts[1], scr_pts[0], (0.0, 0.0, -1.5)], float)
            verts = [carbin.Vertex(tuple(p), (0, 0), (0, 0), (0, 0, -1)) for p in extra_skin]
            fh4.add(self.sections, "body", 1, "dsf_trim_art", verts, np.array([0, 1, 2]))
        self.body = self.sections["body"]
        if kind in ff.BUMPER_ROLES:
            self.body.name = fh4.PANELS[kind.casefold()]

        prefix_name = {"Fenders": "fenders_a_LODS0", "Platform": "body_a_LODS0", "BumperF": "bumperF_a_LODS0"}[kind]
        draws = [
            ("backfacingGeo", scr_pts, scr_nrm, np.array(scr_idx), 0x11),
            ("carpaint", shell_pts, np.tile([0.0, 0.0, -1.0], (4, 1)), np.array(shell_idx), shell_pass),
        ]
        if pierce_shell:
            # An opaque grille-surround triangle inside the fender AABB that crosses z=-1.9
            # cleanly through the screen interior without sharing any edge or vertex.
            pierce_pts = np.array([(-0.4, 0.3, -1.95), (0.4, 0.3, -1.95), (0.0, 0.3, -1.85)], float)
            draws.append(
                ("chrome_satin", pierce_pts, np.tile([0.0, 1.0, 0.0], (3, 1)), np.array([0, 1, 2]), pierce_pass)
            )
        if touch_skin:
            draws.append(("rubbertrim", extra_skin, np.tile([0.0, 0.0, -1.0], (3, 1)), np.array([0, 1, 2]), 0x11))
        if extra is not None:
            draws.append(
                ("backfacingGeo", extra, np.tile([0.0, 0.0, -1.0], (len(extra), 1)), np.arange(len(extra)), 0x11)
            )

        self.model.meshes = []
        self.model.materials = []
        for i, (mname, _, _, _, rpass) in enumerate(draws):
            self.model.meshes.append(
                Obj(**(vars(self.mesh) | {"name": prefix_name, "material_id": i, "render_pass": rpass}))
            )
            self.model.materials.append(Obj(name=mname, params=self.mat.params))

        def decode(model, mesh):
            _, p, n, idx, _ = draws[model.meshes.index(mesh)]
            return p, n, 0, idx

        with patch.object(fh4, "decode", decode):
            return list(ff.collect(kind, self.model, 2, self.body, 0))

    def test_free_fender_screen_requires_centreline_containment_and_clean_edges(self):
        # Single-piece disconnected centreline-straddling screen inside fenders_a AABB.
        (piece,) = self.free_fender_screen()
        self.assertEqual(piece.required_role, ff.FRONT_STRUCTURE)
        self.assertEqual(piece.contacts, [])
        self.assertEqual(piece.triangles.tolist(), [[0, 1, 2]])

        # Split multi-piece screen joined along an exact reversed seam preserves split normals.
        (split_piece,) = self.free_fender_screen(split=True)
        self.assertEqual(split_piece.required_role, ff.FRONT_STRUCTURE)
        self.assertEqual(split_piece.contacts, [])
        self.assertEqual(split_piece.triangles.tolist(), [[0, 1, 2], [3, 4, 5]])
        self.assertFalse(np.array_equal(split_piece.normals[1], split_piece.normals[3]))

        # One-sided, out-of-shell, non-opaque-shell, skin-touching, and non-fender cases are rejected.
        self.assertEqual(self.free_fender_screen(one_sided=True), [])
        self.assertEqual(self.free_fender_screen(outside_shell=True), [])
        self.assertEqual(self.free_fender_screen(shell_pass=0x38), [])
        self.assertEqual(self.free_fender_screen(touch_skin=True), [])
        for other_kind in ("Platform", "BumperF"):
            with self.subTest(kind=other_kind):
                self.assertEqual(self.free_fender_screen(kind=other_kind), [])

        # Extra same-direction or opposing face on an outer boundary or internal seam vetoes the screen.
        extra_boundary = np.array([(0.6, 0.2, -1.9), (-0.6, 0.2, -1.9), (0.0, 0.1, -1.9)], float)
        self.assertEqual(self.free_fender_screen(extra=extra_boundary), [])
        extra_seam = np.array([(0.0, 0.2, -1.9), (0.0, 0.5, -1.9), (0.2, 0.4, -1.9)], float)
        self.assertEqual(self.free_fender_screen(split=True, extra=extra_seam), [])

    def test_free_fender_screen_rejects_opaque_shell_triangle_intersection(self):
        # Screen inside the fender AABB that pierces an opaque grille-surround triangle is rejected,
        # while the same screen without an opaque intersection remains accepted.
        self.assertEqual(len(self.free_fender_screen()), 1)
        self.assertEqual(self.free_fender_screen(pierce_shell=True), [])
        self.assertEqual(self.free_fender_screen(split=True, pierce_shell=True), [])
        # Non-opaque passes (0x38) are not part of the opaque fender shell.
        self.assertEqual(len(self.free_fender_screen(pierce_shell=True, pierce_pass=0x38)), 1)

        # Direct triangle-triangle exact intersection invariants (strict interior only).
        base = np.array([(-0.5, 0.0, 0.0), (0.5, 0.0, 0.0), (0.0, 1.0, 0.0)], float)
        piercing = np.array([(-0.2, 0.3, -0.1), (0.2, 0.3, -0.1), (0.0, 0.3, 0.1)], float)
        disjoint = np.array([(-0.2, 0.3, -0.2), (0.2, 0.3, -0.2), (0.0, 0.3, -0.1)], float)
        vertex_touch = np.array([(0.0, 0.5, 0.0), (-0.2, 0.5, 0.2), (0.2, 0.5, 0.2)], float)
        coplanar_overlap = np.array([(-0.2, 0.1, 0.0), (0.2, 0.1, 0.0), (0.0, 0.8, 0.0)], float)
        coplanar_adjacent = np.array([(-0.5, 0.0, 0.0), (0.5, 0.0, 0.0), (0.0, -1.0, 0.0)], float)
        self.assertTrue(ff._triangles_intersect(base, piercing))
        self.assertTrue(ff._triangles_intersect(base, coplanar_overlap))
        self.assertFalse(ff._triangles_intersect(base, disjoint))
        self.assertFalse(ff._triangles_intersect(base, vertex_touch))
        self.assertFalse(ff._triangles_intersect(base, coplanar_adjacent))

    def test_free_fender_screen_binds_only_to_unique_drawn_front_structure(self):
        (piece,) = self.free_fender_screen()
        front, front2, chassis = (0, 11), (0, 12), (0, 0)
        mat = b"material"

        def draw(roles):
            builder = Builder(b"test", layout={mat: (32, 0)})
            return list(ff.draw([piece], 1, [self.body], {}, builder, Placement(0, 0), self.backing_textures(), roles))

        # Unique drawn role-37 panel receives the screen.
        ((pair, sub),) = draw({chassis: 38, front: 37})
        self.assertEqual((pair, sub.index_count), (front, 3))
        # Missing role 37 (chassis only) or ambiguous multiple role-37 panels never draw it.
        self.assertEqual(draw({chassis: 38}), [])
        self.assertEqual(draw({chassis: 38, front: 37, front2: 37}), [])
        # Late damage hook attaches to role 37 without modifying original box or falling back to chassis.
        self.check_damage_hook(piece, front, Obj(role=37, records=[]), votes={})
        self.check_damage_hook(piece, chassis, Obj(role=38, records=[]), votes={}, accepted=False)
