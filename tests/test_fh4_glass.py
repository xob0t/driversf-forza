"""FH4 window and opaque glass shader routes. No media or Blender required."""

import unittest
from copy import copy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from dsfforza.convert import fh4, fh4_glass, glass
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.damage.host import section_rule
from dsfforza.convert.fh4.materials import _mesh_role
from dsfforza.convert.forza2dsf.vertices import glass_link, interior_glass_skin


def material(name, shader):
    return SimpleNamespace(name=name, params=SimpleNamespace(shader_name=shader, parameters={}))


class DoorPanes(unittest.TestCase):
    @staticmethod
    def part(kind, name, shader, *, bone="boneDoorLF", mask=2):
        rig = SimpleNamespace(bones=[SimpleNamespace(name=bone, transform=np.eye(4))])
        mesh = SimpleNamespace(
            name=name + "_a",
            render_pass=28,
            levels_of_detail=mask,
            material_id=0,
            bone_index=0,
            skinning_elements_count=0,
        )
        model = SimpleNamespace(
            attachment=(0, name + ".modelbin"),
            draw_groups=2 if kind == "InteriorWindows" else 1,
            meshes=[mesh],
            materials=[material("slot", shader)],
            skeleton=rig,
        )
        return kind, model, mask

    def setUp(self):
        self.door = self.part("Doors", "doorlf", "carpaint_standard", mask=10)
        self.glass = self.part("Windows", "glasslf", "car_window", mask=10)
        self.inner = self.part("InteriorWindows", "glasslfint", "car_window_interior")
        self.parts = [self.door, self.glass, self.inner]
        self.track = Mock()
        self.closed = np.array([0, 0, 0, 1])
        self.track.orientation.sample.side_effect = lambda time: np.array([0, 1, 0, 0]) if time else self.closed
        self.motion = self.enterContext(patch.object(fh4, "motion", return_value=(1, self.track, None)))

    def test_front_door_and_slide_share_one_rigid_opening_track(self):
        slide = self.part("Windows", "glasslf", "car_window")
        archive = object()
        self.assertEqual(fh4_glass.door_panes([slide, *self.parts], set(), archive), {"glasslf"})
        self.motion.assert_called_once_with(archive, "doorLF_open", "boneDoorLF")
        self.assertFalse(fh4_glass.front_inserts(self.parts, set()))

    def read(self):
        parts = [(*part, 0, False) for part in self.parts]
        scene = SimpleNamespace(part_wheels=SimpleNamespace(models=[]))
        triangle = (None, [None] * 3, np.arange(3), False)
        sections, cabin, names = {}, {}, set()
        with (
            patch.object(fh4.parts, "models", return_value=parts),
            patch.object(fh4.parts, "mesh_data", return_value=triangle),
        ):
            displays = fh4.read_parts(
                None,
                scene,
                (0, 1),
                None,
                Mock(),
                sections,
                cabin,
                {},
                has_clips=False,
                hidden=(),
                inputs={},
                archive=object(),
                door_panes=names,
            )
        self.assertEqual(displays, [])
        return sections, cabin, names

    def test_reader_preserves_sections_until_host_assignment(self):
        sections, cabin, names = self.read()
        self.assertEqual(names, {"glassLF"})
        self.assertIn("glassLF", sections)
        self.assertNotIn("glassLF_fh4", sections)
        self.assertEqual(set(cabin), {"glassLF"})

    def test_draw_identity_precedes_pass_selection_and_survives_both_views(self):
        model = self.door[1]
        model.draw_groups = fh4.EXTERIOR | fh4.COCKPIT
        first = model.meshes[0]
        skipped = copy(first)
        skipped.render_pass = 0
        model.meshes.extend([skipped, copy(first)])
        second = self.part("Doors", "doorlf", "carpaint_standard", mask=10)
        second[1].attachment = (7, model.attachment[1])
        self.parts.append(second)
        sections, cabin, _ = self.read()
        skin = sections["body"].subsections
        self.assertEqual([(u.origin.attachment, u.origin.mesh) for u in skin if u.lod == 1], [(0, 0), (0, 2), (7, 0)])
        self.assertIs(skin[0].origin, skin[1].origin)
        self.assertIs(skin[0].origin, cabin["body"].subsections[0].origin)
        pane = sections["glassLF"].subsections[0].origin
        self.assertEqual(pane.bone, "boneDoorLF")
        self.assertEqual(pane.transform, skin[0].origin.transform)
        self.assertNotEqual(pane, cabin["glassLF"].subsections[0].origin)
        self.assertEqual([u.origin for u in self.read()[0]["body"].subsections], [u.origin for u in skin])

    def test_no_origin_for_unproved_pane_or_unrelated_companions(self):
        wrong = self.part("Doors", "doorhandlelf", "ext_simplemetal")
        wrong[1].skeleton.bones[0].transform[0, 3] = 1
        skinned = self.part("Doors", "doorhandlelf", "ext_simplemetal")
        skinned[1].meshes[0].skinning_elements_count = 1
        self.parts.extend([wrong, skinned, self.part("Doors", "doorhandlelf", "ext_simplemetal", bone="root")])
        sections, _, _ = self.read()
        self.assertEqual(
            [isinstance(u, fh4_glass.DoorSection) for u in sections["body"].subsections],
            [True, True, False, False, False],
        )
        self.motion.side_effect = ValueError("no clip")
        sections, cabin, names = self.read()
        self.assertFalse(names)
        for section in [*sections.values(), *cabin.values()]:
            self.assertFalse(any(isinstance(u, fh4_glass.DoorSection) for u in section.subsections))

    def test_reconstructed_faces_keep_their_draw(self):
        from tests.test_cutout import _make_atlas, _make_badge_section
        from tests.test_lights import _quad

        from dsfforza.convert import cutout, trim_art
        from dsfforza.convert.damage import exposed

        source = self.read()[0]["body"].subsections[0]
        section = _make_badge_section([(10, 10), (13, 10), (10, 13)])
        section.subsections = [replace(source, material="badge", indices=[0, 1, 2])]
        atlas = _make_atlas(64, lambda x, y: (x, y) != (10, 10))
        (cut,), report = cutout.cut_alpha_tested([section], atlas)
        self.assertEqual(report["body/badge"]["cut"], 1)
        self.assertIs(cut.subsections[0].origin, source.origin)

        section = _quad("body", "frame", -0.7, 0)
        section.subsections = [replace(source, material="frame", indices=section.subsections[0].indices)]
        with patch.object(exposed, "zone_votes", return_value=["bay", None]):
            (split,), _ = exposed.split_exposed([section], SimpleNamespace(dy=0, dz=0), visible=False)
        with (
            patch.object(trim_art, "classify_charts", return_value=[(trim_art.DETAIL, None), None]),
            patch.object(trim_art, "seen_from_outside", return_value=[True]),
        ):
            (art,), _ = trim_art.split_trim_art([section], atlas, settings={})
        for result in (split, art):
            self.assertEqual(len(result.subsections), 2)
            for sub in result.subsections:
                self.assertIs(sub.origin, source.origin)
                self.assertEqual(len(sub.triangles()), 1)

    def test_assignment_keeps_trim_and_cache_membership_on_a_coarse_retry(self):
        from tests.test_damage import _plan
        from tests.test_lights import _quad

        pair = (10, 11)
        pane = _quad("glassLF", "window", -0.7, 0)
        self.parts.append(self.part("Windows", "glasslf", "int_simplediffuse"))
        window, _, opaque = self.read()[0]["glassLF"].subsections
        indices = pane.subsections[0].indices
        glass = replace(window, lod=5, indices=indices)
        trim = replace(opaque, lod=5, indices=indices[:3])
        pane.subsections = [glass, trim, replace(trim, indices=indices[3:])]
        plan = _plan({(0, 0): [(0, 0, 0)]}, {(0, 0): 38, pair: 31})
        plan.panels[pair].part = 18
        plan.panels[pair].records = [SimpleNamespace(hinge=1)]
        plan.place = SimpleNamespace(dy=0, dz=0)
        plan.car = SimpleNamespace(body=[pane], scene=SimpleNamespace(door_panes={"glassLF"}))
        plan._nearest_pairs = lambda points, *_: [plan.chassis] * len(points)
        for moving in (False, True):
            plan.swinging = {pair} if moving else set()
            plan._assign, plan._members, plan.report, plan._host_cache = {}, {}, {}, {}
            labels = plan.assignment(plan.car.body, 5)
            self.assertEqual(labels[id(glass), 0], pair if moving else plan.chassis)
            self.assertEqual(labels[id(trim), 0], plan.chassis)
            expected = {(glass.origin, pair if moving else plan.chassis): 2, (trim.origin, plan.chassis): 2}
            self.assertEqual(fh4_glass.door_assignments(plan, 5), expected)
            plan._assign.clear()
            plan._members.clear()
            plan.swinging.clear()
            self.assertIs(plan.assignment(plan.car.body, 5), labels)
            self.assertEqual(fh4_glass.door_assignments(plan, 5), expected)
            self.assertEqual(pair in plan.swinging, moving)
            self.assertEqual(pair in plan._members[id(plan.car.body), 5], moving)

    def test_only_a_confirmed_cabin_link_overrides_front_facing_normals(self):
        front, door, chassis = bytes((0, 4, 0, 1)), bytes((9, 10, 0, 1)), bytes((0, 0, 0, 1))
        links = {"front": front, "glassLF": door}
        face = [(0, 0, 1)] * 3
        self.assertEqual(glass_link(links, "glassLF", face, face, chassis), door)
        self.assertEqual(glass_link(links, "glassRF", face, face, chassis), front)
        self.assertEqual(glass_link(links, "glassRF_fh4", face, face, chassis), chassis)

    def test_requires_door_skin_both_views_and_matching_track(self):
        for skip in range(len(self.parts)):
            self.assertFalse(fh4_glass.door_panes(self.parts[:skip] + self.parts[skip + 1 :], set(), None))
        self.track.orientation.sample.side_effect = lambda _: self.closed
        self.assertFalse(fh4_glass.door_panes(self.parts, set(), None))
        self.track.orientation.sample.side_effect = lambda time: -self.closed if time else self.closed
        self.assertFalse(fh4_glass.door_panes(self.parts, set(), None))
        self.motion.side_effect = ValueError("no clip")
        self.assertFalse(fh4_glass.door_panes(self.parts, set(), None))

    def test_one_mixed_or_unsupported_level_excludes_the_side(self):
        for extra in (
            self.part("Windows", "glasslf", "car_window", mask=8, bone="root"),
            self.part("Windows", "glasslfsmall", "car_window"),
            self.part("Windows", "glasslf", "int_simpleglass"),
            self.part("Windows", "glasslf", "car_limotintglass"),
            self.part("Windows", "glasslf", "car_window", mask=16),
            self.part("InteriorWindows", "glasslfint", "car_window_interior", bone="boneWindowLF"),
            self.part("Doors", "doorlf", "carpaint_standard", bone="boneDoorRF"),
        ):
            self.assertFalse(fh4_glass.door_panes([*self.parts, extra], set(), None))
        self.inner[1].skeleton.bones[0].transform[0, 3] = 0.5
        self.assertFalse(fh4_glass.door_panes(self.parts, set(), None))

    def test_requires_a_single_swinging_host_door_on_the_proved_side(self):
        left = SimpleNamespace(pair=(9, 10), part=19, record=SimpleNamespace(hinge=0))
        right = SimpleNamespace(pair=(7, 8), part=21, record=SimpleNamespace(hinge=1))
        panels = {31: [left], 32: [right]}
        damage = SimpleNamespace(panels_with=lambda roles: panels[roles[0]], swinging={right.pair})
        names = {"glassLF", "glassRF_fh4"}
        self.assertFalse(fh4_glass.swinging_panes(damage, names))
        damage.swinging.add(left.pair)
        self.assertEqual(fh4_glass.swinging_panes(damage, names), {"glassLF": left.pair})
        self.assertEqual(fh4_glass.swinging_panes(damage, {"glassRF"}), {"glassRF": right.pair})
        for alternatives in ([], [left, left]):
            panels[31] = alternatives
            self.assertFalse(fh4_glass.swinging_panes(damage, names))
        panels[31] = [left]
        for change in ({"part": None}, {"part": 0}, {"pair": (0, 10)}, {"record": SimpleNamespace(hinge=-1)}):
            with patch.multiple(left, **change):
                damage.swinging.add(left.pair)
                self.assertFalse(fh4_glass.swinging_panes(damage, names))

    def test_cabin_door_links_survive_coarse_and_missing_pane_votes_in_either_order(self):
        left = SimpleNamespace(pair=(10, 11), part=18, record=SimpleNamespace(hinge=0))
        right = SimpleNamespace(pair=(8, 9), part=20, record=SimpleNamespace(hinge=1))
        panels = {31: [left], 32: [right]}
        body = [SimpleNamespace(name=n, subsections=[object()]) for n in ("glassLF", "glassRF")]
        lf, rf = (id(s.subsections[0]) for s in body)
        votes = {3: {(lf, 0): left.pair, (rf, 0): right.pair}, 5: {(lf, 0): (0, 0)}}
        damage = SimpleNamespace(
            assignment=lambda _, lod: votes[lod],
            bound=lambda pair: pair,
            panels_with=lambda roles: panels[roles[0]],
            swinging={left.pair, right.pair},
        )
        names = {"glassLF", "glassRF"}
        for lod in (5, 3, 5):
            opts = SimpleNamespace(lods={4: lod, 8: 5, 16: 5})
            skin = interior_glass_skin(damage, SimpleNamespace(body=body), opts)
            if lod == 5:
                self.assertEqual(skin, {"glassLF": bytes((0, 0, 0, 1))})
            skin.update(fh4_glass.cabin_panes(damage, names))
            self.assertEqual(skin, {"glassLF": bytes((10, 11, 0, 1)), "glassRF": bytes((8, 9, 0, 1))})
        damage.swinging.clear()
        self.assertFalse(fh4_glass.cabin_panes(damage, names))


class FrontInserts(unittest.TestCase):
    def setUp(self):
        self.edge = material("gls_clear", "int_simpleglass")
        self.edge.params.parameters = {
            421910975: SimpleNamespace(value=(1, 1, 1, 0)),
            3255745165: SimpleNamespace(value=0.02),
        }
        self.door = self.part("Doors", "doorlf", material("outer", "carpaint_standard"), render_pass=0x11)
        self.pane = self.part("Windows", "glasslf", material("window", "car_window"))
        self.insert = self.part("Windows", "glasslf", self.edge)

    @staticmethod
    def part(kind, name, mat, *, mask=2, render_pass=0x1C, groups=5):
        mesh = SimpleNamespace(material_id=0, name=name + "_a", render_pass=render_pass, levels_of_detail=mask)
        return kind, SimpleNamespace(draw_groups=groups, meshes=[mesh], materials=[mat]), mask

    def test_requires_matching_door_side_and_main_pane_level(self):
        self.assertEqual(fh4_glass.front_inserts([self.insert, self.pane, self.door], set()), {"glasslf"})
        for door in (self.part("Doors", "doorrf", self.edge), self.part("Doors", "doorlf", self.edge, groups=2)):
            self.assertFalse(fh4_glass.front_inserts([self.pane, self.insert, door], set()))
        for insert in (
            self.part("Windows", "glasslf", self.edge, mask=8),
            self.part("Windows", "glasslf", self.edge, render_pass=0x11),
            self.part("Windows", "glasslf", self.edge, groups=2),
            self.part("Windows", "glasslfsmall", self.edge),
            self.part("InteriorWindows", "glasslf", self.edge, groups=39),
        ):
            self.assertFalse(fh4_glass.front_inserts([self.door, self.pane, insert], set()))

    def test_rejects_an_opposing_pair_even_if_only_one_level_has_both_faces(self):
        coarse = self.part("Windows", "glasslf", self.edge, mask=8)
        parts = [self.door, self.pane, self.insert, self.part("Windows", "glasslf", self.pane[1].materials[0], mask=8)]
        self.assertEqual(fh4_glass.front_inserts([*parts, coarse], set()), {"glasslf"})
        self.assertFalse(fh4_glass.front_inserts([*parts, coarse, coarse], set()))

    def test_read_parts_joins_both_views_without_promoting_trim_or_other_doors(self):
        scene = SimpleNamespace(part_wheels=SimpleNamespace(models=[]))
        inner = material("pane", "car_window_interior")
        trim = material("frame", "int_simplediffuse")
        parts = [
            self.part("Windows", "glasslf", self.edge, groups=3),
            self.part("Windows", "glasslf", trim, render_pass=0x11),
            self.part("InteriorWindows", "glasslfint", inner, groups=2),
            self.part("Windows", "glassrf", self.edge),
            self.pane,
            self.door,
        ]
        models = [(*part, 0, False) for part in parts]
        sections, cabin = {}, {}
        triangle = (None, [None] * 3, np.arange(3), False)
        with (
            patch.object(fh4.parts, "models", return_value=models),
            patch.object(fh4.parts, "mesh_data", return_value=triangle),
        ):
            fh4.read_parts(
                None, scene, (0, 1), None, Mock(), sections, cabin, {}, has_clips=False, hidden=(), inputs={}
            )
        for view, lod in ((sections, 1), (cabin, 0)):
            panel = view["glassLF_fh4"]
            self.assertEqual([(s.material, s.lod) for s in panel.subsections], [("window", lod)] * 2)
            self.assertNotIn("glassRF_fh4", view)
        self.assertEqual([s.material for s in sections["glassLF"].subsections], ["dsf_trim_art"])
        self.assertEqual(set(cabin), {"glassLF_fh4"})

    def test_transmission_uses_rgb_and_separate_opacity(self):
        parts = [self.insert, self.pane, self.door]
        params = self.edge.params.parameters
        for key, value in ((421910975, (0, 0, 0, 1)), (3255745165, 1), (3255745165, None), (421910975, None)):
            with self.subTest(key=key, value=value), patch.dict(params, {key: SimpleNamespace(value=value)}):
                self.assertFalse(fh4_glass.front_inserts(parts, set()))
        self.edge.name = "gls_window"
        self.assertFalse(fh4_glass.front_inserts(parts, set()))


class WindowRoles(unittest.TestCase):
    def test_rear_transmission_survives_slot_aliases_and_clear_label(self):
        for name in ("ID21_gls_window", "windshield_gls", "gls_windows", "gls_clear"):
            with self.subTest(name=name):
                role = fh4.role("Windows", "glassr", material(name, "car_rearglass"))
                self.assertEqual(role, "window")
                self.assertEqual(fm.TECHNIQUES[role][0], fm.GLASS)

    def test_rear_shader_needs_a_window_attachment_or_recognised_pane(self):
        # The Austin Seven also has car_rearglass on a bumper mesh.
        other = material("metal_ClearCoat_women", "car_rearglass")
        heater = material("gls_edge", "ch1_alphablend")
        self.assertEqual(fh4.role("BumperF", "bumperf", other), "dsf_trim_art")
        for kind, part in (("Windows", "glassm"), ("Windows", "trunkglass"), ("trunk", "trunkglass")):
            self.assertEqual(fh4.role(kind, part, material("gls_clear", "car_rearglass")), "window")
        for part in ("sunglass", "glssunroof"):
            self.assertEqual(fh4.role("Windows", part, material("gls_limotint", "car_window")), "window")
        self.assertEqual(fh4.role("Windows", "glassr", heater), "dsf_trim_art")
        self.assertIsNone(fh4.role("Windows", "glassr", material("gls_clear", "int_simpleglass")))

    def test_opaque_roof_follows_named_limo_glass_not_the_rear_window(self):
        # The I-PACE uses ID21_gls_window for three distinct shader programs.
        roof = material("ID21_gls_window", "car_limotintglass")
        named = material("gls_limotint", "car_limotintglass")
        side = material("ID21_gls_window", "car_window")
        role = fh4.role("Platform", "body", roof)
        self.assertEqual(role, fh4.role("Platform", "body", named))
        self.assertEqual(role, "black_glass")
        self.assertEqual(fm.TECHNIQUES[role][0], fm.TRIM)
        self.assertEqual(fh4.role("Windows", "glasslr", side), "window")
        self.assertEqual(fm.classify_cockpit(role, "body")[0], fm.TEXTURED)
        sheet = fh4.Sheets(None)
        sheet.uv(roof, None, 0, 3)
        self.assertEqual(sheet.cells, {(0, 0, 0): 0})
        self.assertFalse(sheet.unresolved)

    def test_opaque_shader_keeps_cabin_and_explicit_special_roles(self):
        dash = material("11_gls_limotint|dashstructurebezels_a", "car_limotintglass")
        mirror = material("mirrorleft", "car_limotintglass")
        self.assertEqual(fh4.role("Dash", "dashstructurebezels", dash), "interior")
        self.assertEqual(fh4.role("Doors", "wingmirrorl", mirror), "mirrorLeft")


class DriverDraws(unittest.TestCase):
    def test_windscreen_strip_is_opaque_only_with_forced_coverage(self):
        mat = material("gls_clear", "int_ch1_windshieldlivery_001")
        mat.banner_flags = 0
        fields = mat.params.parameters
        fields.update(
            {
                2561877057: SimpleNamespace(value=(0, 0, 0, 1)),
                65870207: SimpleNamespace(value=1.0),
                3073366582: SimpleNamespace(value=False),
                1395131121: SimpleNamespace(value=True),
                4238628311: SimpleNamespace(path="banner"),
            }
        )
        mesh = SimpleNamespace(name="glassFIntLivery_a", render_pass=0x3C, material_id=0, levels_of_detail=3)
        model = SimpleNamespace(draw_groups=38, meshes=[mesh], materials=[mat])

        def selected():
            return list(fh4.selected_meshes("InteriorWindows", model, 3, set()))

        self.assertEqual(selected(), [(mesh, "glassfintlivery", mat, [], True)])
        self.assertFalse(fh4.driver_draw("Windows", "glassf", mesh, mat, set()))
        self.assertEqual(fh4.role("InteriorWindows", "glassfintlivery", mat), "dsf_trim_art")
        self.assertFalse(fh4.inner_panes([("InteriorWindows", model, 3, 0)]))
        image = Image.new("RGBA", (4, 4), (240, 240, 240, 254))
        image.info["gamma"] = 0.45455
        fields[2561877057].value = (0.2050787,) * 3 + (1,)
        model.uvs = [[(0.0, 0.0)] + [(0.375, 0.625)] * 3]
        sheets = fh4.Sheets(None)
        with (
            patch.object(fh4.mesh, "decode", return_value=(np.eye(3), np.eye(3), 1, np.arange(3))),
            patch.object(sheets, "texture", return_value=image),
        ):
            _, vertices, indices, _ = fh4.mesh_data(model, mesh, mat, "glassfintlivery", 0, sheets)
            self.assertEqual(sheets.cells, {(240, 240, 240): 0})
            self.assertEqual(len(vertices), 3)
            np.testing.assert_array_equal(indices, np.arange(3))
            model.uvs[0][2] = (0.5, 0.625)
            _, _, indices, _ = fh4.mesh_data(model, mesh, mat, "glassfintlivery", 0, sheets)
            self.assertEqual(len(indices), 0)
        for key, value in ((65870207, 0.85), (1395131121, False), (3073366582, True)):
            with self.subTest(key=key), patch.object(fields[key], "value", value):
                self.assertFalse(fh4.opaque_banner(mat))
                if key == 3073366582:
                    # use_mask=True without BANNER_MASK (3809937978) fails closed.
                    self.assertFalse(selected())
                else:
                    # Fractional zero-flag banners route to kind-1 FORZA_Trim_LOD1 (#937).
                    self.assertEqual(selected(), [(mesh, "glassfintlivery", mat, [], True)])
                    self.assertEqual(fh4.role("InteriorWindows", "glassfintlivery", mat), "interior_banner.fh4")
            with patch.dict(fields):
                del fields[key]
                self.assertFalse(selected())
        for flag in (256, None):
            with patch.object(mat, "banner_flags", flag):
                self.assertFalse(selected())
        model.draw_groups = 1
        self.assertFalse(selected())

    def test_glazing_hygiene_limotint_lego_tir_senna_and_atomic_punk(self):
        # 1. car_limotintglass with gls_window/gls_winddow/gls_windsheild -> black_glass (no collateral diffs).
        for slot in ("gls_window", "gls_winddow", "gls_windsheild"):
            self.assertEqual(fh4.role("Windows", "glassf", material(slot, "car_limotintglass")), "black_glass")
        self.assertEqual(fh4.role("Platform", "body", material("carpaint", "car_limotintglass")), "body_fh4")
        self.assertIsNone(fh4.role("Windows", "glassf", material("gls_clear", "car_limotintglass")))
        self.assertEqual(fh4.role("Dash", "dash", material("11_limo", "car_limotintglass")), "interior")

        # 2. gls_backface_totalinternalreflection omitted on exterior and cockpit draws.
        tir = material("gls_backface", "gls_backface_totalinternalreflection")
        for kind, part in (("PrimaryLights", "glasslhl"), ("SecondaryLights", "glassltl"), ("Platform", "body")):
            self.assertIsNone(fh4.role(kind, part, tir))

        # 3. LEG_Senna_19 InteriorWindows car_windsheild_lego omitted in inner_panes and driver_draw.
        lego_ext = material("InternalReflection", "car_windsheild_lego")
        lego_int = material("gls_clear", "car_windsheild_interior_lego")
        mesh = SimpleNamespace(name="glassFInt_a", render_pass=0x1C, levels_of_detail=2, material_id=0)
        m_ext = SimpleNamespace(draw_groups=38, meshes=[mesh], materials=[lego_ext])
        m_int = SimpleNamespace(draw_groups=38, meshes=[mesh], materials=[lego_int])
        self.assertEqual(fh4.inner_panes([("InteriorWindows", m_ext, 2, 0, False)]), set())
        self.assertEqual(fh4.inner_panes([("InteriorWindows", m_int, 2, 0, False)]), {"glassf"})
        self.assertFalse(fh4.driver_draw("InteriorWindows", "glassfint", mesh, lego_ext, set()))
        self.assertTrue(fh4.driver_draw("InteriorWindows", "glassfint", mesh, lego_int, set()))
        self.assertTrue(fh4.driver_draw("Windows", "glassf", mesh, lego_ext, set()))

        # 4. PLY_AtomicPunkBJ_59 Windows/glassc (car_windsheild) -> glassF; other glassc shaders stay body.
        def run_glassc(shader):
            m = SimpleNamespace(
                draw_groups=1,
                attachment=(0, "glassc_a.modelbin"),
                skeleton=SimpleNamespace(bones=[SimpleNamespace(name="root", transform=np.eye(4))]),
                meshes=[
                    SimpleNamespace(
                        name="glassC_a",
                        render_pass=0x1C,
                        levels_of_detail=2,
                        material_id=0,
                        bone_index=0,
                        skinning_elements_count=0,
                        morph_weights_count=0,
                    )
                ],
                materials=[material("gls_window", shader)],
            )
            sections, cabin = {}, {}
            scene = SimpleNamespace(part_wheels=SimpleNamespace(models=[]))
            tri = (np.zeros((3, 3)), [None] * 3, np.arange(3), False)
            with (
                patch.object(fh4.parts, "models", return_value=[("Windows", m, 2, 0, False)]),
                patch.object(fh4.parts, "mesh_data", return_value=tri),
            ):
                fh4.read_parts(
                    None, scene, (0, 1), None, Mock(), sections, cabin, {}, has_clips=False, hidden=(), inputs={}
                )
            return sections

        self.assertIn("glassF", run_glassc("car_windsheild"))
        for other in ("car_window", "int_simpleglass", "car_limotintglass"):
            secs = run_glassc(other)
            self.assertNotIn("glassF", secs, other)
            self.assertIn("body", secs, other)

    def test_blended_banner_d3d11_decoding_and_non_iw_driver_only(self):
        import struct

        from dsfforza.convert.fh4 import materials as fh4_mat
        from dsfforza.convert.fh4 import sheets as fh4_sheets

        def make_dx10_dds(fmt: int, w: int, h: int, payload: bytes) -> bytes:
            hdr = bytearray(148)
            hdr[0:4] = b"DDS "
            struct.pack_into("<IIII", hdr, 4, 124, 0x1007, h, w)
            struct.pack_into("<II", hdr, 76, 32, 0x4)
            hdr[84:88] = b"DX10"
            struct.pack_into("<I", hdr, 108, 0x1000)
            struct.pack_into("<IIII", hdr, 128, fmt, 3, 0, 1)
            return bytes(hdr) + payload

        # BC4_UNORM (DXGI 80): single 4x4 block with all red = 255 -> (1, 0, 0, 1), NOT greyscale (1, 1, 1, 1)!
        bc4_full = make_dx10_dds(80, 4, 4, bytes([255, 255, 0, 0, 0, 0, 0, 0]))
        bc4_zero = make_dx10_dds(80, 4, 4, bytes(8))
        # DXGI 28 (R8G8B8A8_UNORM, linear RGB like DXGI 98): linear 0.25 -> sRGB ~137.
        lin_rgba = make_dx10_dds(28, 4, 4, bytes([64, 0, 0, 128]) * 16)
        # DXGI 29 (R8G8B8A8_UNORM_SRGB, like DXGI 99): sRGB 255 red, alpha 0.
        srgb_rgba = make_dx10_dds(29, 4, 4, bytes([0, 255, 0, 0]) * 16)
        # 8x8 mask (DXGI 80, 4 blocks) where top half = 255, bottom half = 0.
        mask_8x8 = make_dx10_dds(80, 8, 8, bytes([255, 255, 0, 0, 0, 0, 0, 0]) * 2 + bytes(8) * 2)

        blobs = {
            "bc4_full": bc4_full,
            "bc4_zero": bc4_zero,
            "lin_rgba": lin_rgba,
            "srgb_rgba": srgb_rgba,
            "mask_8x8": mask_8x8,
        }
        ns = {
            "Texture": SimpleNamespace(
                from_path=lambda p: SimpleNamespace(buffer=blobs[p]) if p in blobs else None,
            )
        }

        def make_banner(
            diff_path, *, opacity=0.8, use_mask=False, force_cov=True, base=(0.0, 0.0, 0.0, 1.0), mask=None
        ):
            m = material("blackglass", fh4_mat.WINDSCREEN_LIVERY)
            m.banner_flags = 0
            p = m.params.parameters
            p[fh4_mat.BANNER_BASE] = SimpleNamespace(value=base)
            p[fh4_mat.BANNER_OPACITY] = SimpleNamespace(value=opacity)
            p[fh4_mat.BANNER_USE_MASK] = SimpleNamespace(value=use_mask)
            p[fh4_mat.BANNER_FORCE_COVERAGE] = SimpleNamespace(value=force_cov)
            p[fh4_mat.BANNER_DIFFUSE] = SimpleNamespace(path=diff_path)
            if mask is not None:
                p[fh4_mat.BANNER_MASK] = SimpleNamespace(path=mask)
            return m

        # 1. BC4_UNORM all-255 red -> red (255, 0, 0), alpha 1.0 * 0.8 = 204 (not greyscale!).
        sh = fh4_sheets._bake_banner_sheet(ns, make_banner("bc4_full", opacity=0.8, force_cov=False), {}, {}, {})
        self.assertIsNotNone(sh)
        np.testing.assert_array_equal(sh.rgba[0, 0], [255, 0, 0, 204])

        # 2. BC4_UNORM all-zero (like FOR_FocusRSRXG10_16) -> pure black (0, 0, 0), alpha 0.6 -> 153.
        sh0 = fh4_sheets._bake_banner_sheet(ns, make_banner("bc4_zero", opacity=0.6, force_cov=True), {}, {}, {})
        np.testing.assert_array_equal(sh0.rgba[0, 0], [0, 0, 0, 153])

        # 3. Linear UNORM (like DXGI 98) encodes linear RGB to sRGB; alpha stays linear.
        sh_lin = fh4_sheets._bake_banner_sheet(ns, make_banner("lin_rgba", opacity=0.7, force_cov=False), {}, {}, {})
        self.assertGreater(int(sh_lin.rgba[0, 0, 0]), 120)
        self.assertEqual(int(sh_lin.rgba[0, 0, 1]), 0)
        self.assertAlmostEqual(int(sh_lin.rgba[0, 0, 3]), round((128 / 255) * 0.7 * 255), delta=1)

        # 4. use_mask=True with mismatched 4x4 diffuse and 8x8 BC4 mask (like FOR_Phoenix_16 & FiestaWRC).
        sh_mask = fh4_sheets._bake_banner_sheet(
            ns,
            make_banner("srgb_rgba", opacity=0.5, use_mask=True, force_cov=False, mask="mask_8x8"),
            {},
            {},
            {},
        )
        self.assertEqual(sh_mask.rgba.shape, (8, 8, 4))
        np.testing.assert_array_equal(sh_mask.rgba[0, 0], [0, 255, 0, 128])
        np.testing.assert_array_equal(sh_mask.rgba[7, 0], [0, 255, 0, 0])

        # 5. use_mask=True + force_cov=True with zero mask uses base (not green t17!).
        sh_fc = fh4_sheets._bake_banner_sheet(
            ns,
            make_banner(
                "srgb_rgba",
                opacity=0.8,
                use_mask=True,
                force_cov=True,
                base=(0.0, 0.0, 0.0, 1.0),
                mask="bc4_zero",
            ),
            {},
            {},
            {},
        )
        np.testing.assert_array_equal(sh_fc.rgba[0, 0], [0, 0, 0, 204])

        # 6. Non-InteriorWindows draw (e.g. Pillar/Doors/Gauges) strips exterior lods and stays driver-only.
        mesh = SimpleNamespace(name="doorCardCustomLF_a", render_pass=0x1C, material_id=0, levels_of_detail=3)
        mat = make_banner("srgb_rgba", opacity=0.5715, use_mask=True, force_cov=False, mask="mask_8x8")
        model = SimpleNamespace(draw_groups=3, meshes=[mesh], materials=[mat])
        self.assertEqual(
            list(fh4.selected_meshes("Doors", model, 3, set())), [(mesh, "doorcardcustomlf", mat, [], True)]
        )
        self.assertEqual(fh4.role("Doors", "doorcardcustomlf", mat), "interior_banner.fh4")
        # Nonzero banner_flags fails closed even outside InteriorWindows.
        mat.banner_flags = 0x100
        self.assertEqual(list(fh4.selected_meshes("Doors", model, 3, set())), [])

    def test_constant_banner_mixes_linear_colour_and_rejects_ambiguous_samples(self):
        fields = {
            fh4.BANNER_BASE: SimpleNamespace(value=(0, 0, 0, 1)),
            fh4.BANNER_DIFFUSE: SimpleNamespace(path="banner"),
        }
        image = Image.new("RGBA", (4, 4), (255, 0, 0, 128))
        image.info["gamma"] = 0.45455
        image.putpixel((1, 2), (0, 0, 255, 255))
        sheets = SimpleNamespace(texture=lambda _: image)
        # The reader stores V flipped. The red sample at (1,1) mixes over black.
        uv = np.array([(0.375, 0.625)] * 3)
        self.assertEqual(fh4.banner_colour(sheets, fields, uv), (188, 0, 0))
        uv[:, 1] = 0.5  # Point and linear filtering disagree at the row boundary.
        self.assertIsNone(fh4.banner_colour(sheets, fields, uv))
        uv[1, 1] = 0.625
        self.assertIsNone(fh4.banner_colour(sheets, fields, uv))

    def test_view_and_lod_are_independent(self):
        # LODS0 is shared. SLOD alone is not a second source for the same view.
        self.assertEqual(fh4.view_lods("Doors", 39, 3), ([1], True))
        self.assertEqual(fh4.view_lods("Doors", 39, 1), ([], False))
        self.assertEqual(fh4.view_lods("Doors", 39, 64), ([5], False))
        self.assertEqual(fh4.view_lods("Windows", 5, 3), ([1], False))
        self.assertEqual(fh4.view_lods("InteriorWindows", 39, 3), ([], True))
        self.assertEqual(fh4.view_lods("Dash", 34, 2), ([], True))

    def test_only_driver_visible_primary_panes_replace_outer_faces(self):
        def attachment(group, mask, shader):
            mesh = SimpleNamespace(material_id=0, render_pass=28, levels_of_detail=2, name="glassLFInt_a_LOD0")
            model = SimpleNamespace(draw_groups=group, meshes=[mesh], materials=[material("slot", shader)])
            return "InteriorWindows", model, mask, 0, False

        for item in (
            attachment(1, 2, "car_window_interior"),
            attachment(2, 1, "car_window_interior"),
            attachment(2, 2, "int_simplediffuse"),
            attachment(2, 2, "int_simpleglass"),
        ):
            self.assertFalse(fh4.inner_panes([item]))
        panes = fh4.inner_panes([attachment(38, 3, "car_window_interior")])
        self.assertEqual(panes, {"glasslf"})
        for part in ("glasslf", "glasslfsmall"):
            self.assertFalse(fh4.driver_draw("Windows", part, None, material("outer", "car_window"), panes))
        self.assertTrue(fh4.driver_draw("Windows", "glasslfvent", None, material("outer", "car_window"), panes))
        self.assertTrue(fh4.driver_draw("Windows", "glassf", None, material("outer", "car_windsheild"), panes))
        self.assertTrue(
            fh4.driver_draw(
                "Windows", "glasslf", SimpleNamespace(render_pass=17), material("frame", "simplediffuse"), panes
            )
        )

    def test_window_direction_and_mirror_side_follow_geometry(self):
        for shader in ("car_windsheild_interior", "car_windsheild_interior_lego", "int_simpleglass"):
            self.assertEqual(fh4.role("InteriorWindows", "glassfint", material("gls_clear", shader)), "frontwindow")
            self.assertEqual(fh4.role("InteriorWindows", "glassrint", material("gls_clear", shader)), "window")
        same = material("ID41_mirrorleft", "carmirrors")
        self.assertEqual(fh4.role("Doors", "wingmirrorl", same), "mirrorLeft")
        self.assertEqual(fh4.role("Doors", "wingmirrorr", same), "mirrorRight")
        self.assertEqual(fh4.role("Pillar", "rearviewmirror", same), "mirrorMiddle")

    def test_inside_opaque_trim_and_unsupported_overlays(self):
        trim = material("frame", "int_simplediffuse")
        mesh = SimpleNamespace(render_pass=17)
        self.assertTrue(fh4.driver_draw("InteriorWindows", "glasslfint", mesh, trim, set()))
        self.assertFalse(fh4.driver_draw("InteriorWindows", "glassfinttircockpit", mesh, trim, set()))
        mesh.render_pass = 28
        alpha = material("overlay", "ch1_alphablend")
        self.assertFalse(fh4.driver_draw("InteriorWindows", "glassrint", mesh, alpha, set()))
        alpha.params.parameters[fh4.OPACITY] = SimpleNamespace(path="DefrostLines_001_opac")
        self.assertTrue(fh4.driver_draw("InteriorWindows", "glassrint", mesh, alpha, set()))

    def test_both_window_attachments_distinguish_layers_from_opaque_bases(self):
        for kind in ("Windows", "InteriorWindows"):
            for shader, render_pass, keep in (
                ("car_windsheildbanner", 0x38, False),
                ("gls_ch1glossopacityemissive", 0x3C, False),
                ("int_ch1_normdiffuseopacity", 0x38, False),
                ("car_windsheildbanner_livery", 0x11, True),
                ("car_window_interior", 0x1C, True),
                ("carmirrors", 0x11, True),
            ):
                with self.subTest(kind=kind, shader=shader):
                    mesh = SimpleNamespace(render_pass=render_pass)
                    self.assertEqual(
                        fh4.driver_draw(kind, "glassfintlivery", mesh, material("layer", shader), set()), keep
                    )
        alpha = material("lines", "ch1_alphablend")
        alpha.params.parameters[fh4.OPACITY] = SimpleNamespace(path="defrostlines_001_opac")
        mesh = SimpleNamespace(render_pass=0x1C)
        self.assertTrue(fh4.driver_draw("Windows", "glassr", mesh, alpha, set()))
        self.assertFalse(fh4.driver_draw("Windows", "glassf", mesh, alpha, set()))

    def test_pane_sections_reach_the_named_dsf_slots(self):
        mat = material("clear", "car_window_interior")
        for part, section, slot in (
            ("glasslrint", "glassLR", "side_rear"),
            ("glassrrint", "glassRR", "side_rear"),
            ("glasslmint", "glassLM", "side_rear"),
            (" glassRMint", "glassRM", "side_rear"),
            ("glasstint", "glassT", "side_front"),
        ):
            name, tech = fh4.driver_binding("InteriorWindows", part, mat, "body", "window")
            self.assertEqual(name, section)
            self.assertEqual(glass.slot_for(name, (0, 0, 1), (0, 0, 1), tech), (slot, section.lower() + "/" + slot))
        groups = {
            fh4.driver_binding("InteriorWindows", part, mat, "body", "window")[0] for part in ("glassmint", "glasscint")
        }
        self.assertEqual(groups, {"window_glassm", "window_glassc"})
        edge = material("glsedge", "int_simpleglass")
        self.assertEqual(
            fh4.driver_binding("Windows", "glasslf", edge, "glassLF", "dsf_trim_art"), ("glassLF", "window")
        )

    def test_clear_cluster_cover_is_driver_only_and_keeps_chassis_link(self):
        mat = material("ID01_gls_clear|glassgaugecluster_a", "int_simpleglass")
        # The four values stored on REN_Clio197_07, including float32 rounding.
        mat.params.parameters = {
            421910975: SimpleNamespace(value=(1.0, 1.0, 1.0, 1.0)),
            1087173465: SimpleNamespace(value=0.25),
            3255745165: SimpleNamespace(value=0.019999999552965164),
            3179414405: SimpleNamespace(value=1.0),
        }
        part = "glassgaugecluster"
        tech = fh4.role("Gauges", part, mat)
        self.assertEqual(tech, "interior")
        name, draw = fh4.driver_binding("Gauges", part, mat, "interior", tech, render_pass=0x1C)
        self.assertEqual(draw, "glass")
        self.assertIn("/lamp/", glass.slot_for(name, (1, 0, 1), (0, 0, 1), draw)[1])
        self.assertEqual(glass_link({"front": b"wind"}, name, [(1, 0, 1)], [(0, 0, 1)], b"body"), b"body")
        mat.name = "gls_clear"
        self.assertIsNone(fh4.role("Gauges", part, mat))

    def test_cluster_cover_does_not_reclassify_other_passes_or_tints(self):
        mat = material("Glass", "int_simpleglass")
        params = mat.params.parameters = {k: SimpleNamespace(value=v) for k, v in fh4.CLEAR_GAUGE_GLASS.items()}

        def unchanged(kind="Gauges", part="glassgaugecluster", tech="interior", render_pass=0x1C):
            got = fh4.driver_binding(kind, part, mat, "interior", tech, render_pass=render_pass)
            self.assertEqual(got, ("interior", tech))

        unchanged(kind="Dash")
        unchanged(part="gaugecluster")
        unchanged(tech="chrome")
        unchanged(render_pass=0x11)
        mat.params.shader_name = "w_int_simpleglass"
        unchanged()
        mat.params.shader_name = "int_simpleglass"
        with patch.dict(params, {1: SimpleNamespace(value=0)}):
            unchanged()
        with patch.dict(params, {3255745165: SimpleNamespace(value=0.02)}):
            unchanged()
        params[fh4.GLASS_TINT].value = (1.0, 0.0, 0.0, 1.0)
        unchanged()
        del params[fh4.GLASS_TINT]
        unchanged()

    def test_hood_gauge_uses_passive_lens_and_its_own_driver_glass(self):
        mat = material("gls", "int_simpleglass")
        params = mat.params.parameters = {k: SimpleNamespace(value=v) for k, v in fh4.CLEAR_GAUGE_GLASS.items()}
        mesh = SimpleNamespace(render_pass=0x1C)
        part = "glasstachcluster"

        def route(kind="Hood", token=part):
            tech, lods, deferred = _mesh_role(kind, token, mesh, mat, [1], True, {}, None)
            self.assertEqual((lods, deferred), ([1], False))
            return tech

        tech = route()
        self.assertEqual(tech, "detail_glass_fh4")
        name, draw = fh4.driver_binding("Hood", part, mat, "body", tech, render_pass=mesh.render_pass)
        self.assertEqual((name, draw), ("glass_glasstachcluster_fh4", "glass"))
        self.assertEqual(glass_link({"front": b"wind"}, name, [(1, 0, 1)], [(0, 0, 1)], b"lid"), b"lid")
        self.assertEqual(route("Trunk"), "dsf_trim_art")
        self.assertEqual(route(token="damageglass"), "dsf_trim_art")
        mesh.render_pass = 0x3C
        self.assertEqual(route(), "dsf_trim_art")
        mesh.render_pass = 0x1C
        with patch.dict(params, {3255745165: SimpleNamespace(value=0.5)}):
            self.assertEqual(route(), "dsf_trim_art")
        mat.name = "gls_clear"
        self.assertIsNone(route())

    def test_passive_cockpit_covers_cannot_consume_a_windscreen_record(self):
        for src in ("headlightL", "headlightR", "taillight", "body"):
            name, tech = fh4.driver_binding("PrimaryLights", "lenslhl", None, src, "detail_glass_fh4")
            self.assertEqual(name, "light_cover" if src == "body" else src)
            self.assertEqual(fm.classify_cockpit(tech, name)[0], fm.GLASS)
            self.assertIn("/lamp/", glass.slot_for(name, (1, 0, 1), (0, 0, 1), tech)[1])
            self.assertEqual(glass_link({"front": b"wind"}, name, [(1, 0, 1)], [(0, 0, 1)], b"lamp"), b"lamp")
        self.assertEqual(
            fh4.driver_binding("PrimaryLights", "lenslhl", None, "headlightL", "oldhead"), ("headlightL", "oldhead")
        )

    def test_sheet_counts_only_passes_emitted_by_either_view(self):
        def attachment(kind, groups, mask, path):
            mat = material("symbols", "ch1_alphablend")
            mat.params.parameters[fh4.DIFFUSE] = SimpleNamespace(path=path)
            mat.params.parameters[fh4.OPACITY] = SimpleNamespace(path="defrostlines_" + path)
            mat.params.parameters[fh4.HEATER_MASK_ENABLED] = SimpleNamespace(value=True)
            mat.params.parameters[fh4.HEATER_TILING] = SimpleNamespace(value=(1.0, 1.0))
            mesh = SimpleNamespace(name="glassrint_a", render_pass=28, levels_of_detail=mask, material_id=0)
            model = SimpleNamespace(draw_groups=groups, meshes=[mesh], materials=[mat])
            return kind, model, mask, 0, False

        skipped = attachment("Windows", 2, 2, "unsupported")
        skipped[1].meshes[0].name = "glasslf_a"
        sheet = fh4.Sheets(None)
        sheet.plan(
            [
                attachment("InteriorWindows", 3, 64, "coarse"),
                attachment("InteriorWindows", 2, 2, "driver"),
                attachment("Windows", 1, 64, "outside"),
                skipped,
            ],
            set(),
        )
        self.assertEqual(sheet.counts, {"heater_mask": 2, "symbols": 2})

    def test_clear_window_copies_are_separate_by_view_and_lod(self):
        shader = "gls_ch2glossopacityemissive"
        mats = [
            material("gls_clear", shader),
            material("GLS_CLEAR_inside|glasslm_a", shader),
            material("gls_edge", shader),
        ]
        meshes = [
            SimpleNamespace(name="glassLM_a", render_pass=60, levels_of_detail=14, material_id=i) for i in range(3)
        ]
        model = SimpleNamespace(draw_groups=3, meshes=meshes, materials=mats)

        def draws():
            return [
                (m.material_id, lods, driver)
                for m, _, _, lods, driver in fh4.selected_meshes("Windows", model, 14, set())
            ]

        self.assertEqual(draws(), [(0, [1, 2], False), (1, [], True), (2, [1, 2], False)])
        self.assertEqual(fh4.role("Windows", "glasslm", mats[0]), "window")
        self.assertEqual(fh4.role("Windows", "glasslm", mats[1]), "window")
        self.assertEqual(fh4.driver_binding("Windows", "glasslm", mats[1], "body", "window"), ("glassLM", "window"))
        self.assertEqual(fh4.role("Windows", "glasslm", mats[2]), "dsf_trim_art")
        self.assertIsNone(fh4.clear_window_view("PrimaryLights", mats[0]))
        model.draw_groups = 1
        self.assertEqual(draws(), [(0, [1, 2], False), (2, [1, 2], False)])
        model.draw_groups = 2
        meshes[1].levels_of_detail = 8
        self.assertEqual(draws(), [])

    def test_interior_channel_two_glass_keeps_its_main_pane(self):
        mat = material("gls_window_interiorCustom", "int_gls_ch2glossopacityemissive")
        self.assertEqual(fh4.role("InteriorWindows", "glasslfint", mat), "window")
        mesh = SimpleNamespace(name="glasslfint_a", render_pass=28, levels_of_detail=2, material_id=0)
        model = SimpleNamespace(draw_groups=39, meshes=[mesh], materials=[mat])
        self.assertFalse(fh4.inner_panes([("InteriorWindows", model, 2)]))
        self.assertTrue(fh4.driver_draw("InteriorWindows", "glasslfint", mesh, mat, {"glasslf"}))

    def test_insert_panels_use_selected_panes_and_front_door_aliases(self):
        outer = material("gls_clear", "gls_ch2glossopacityemissive")
        inner = material("custom", "int_gls_ch2glossopacityemissive")
        self.assertEqual(fh4.role("Windows", "glassf", outer), "frontwindow")

        def part(kind, name, mat, mask=2):
            mesh = SimpleNamespace(name=name + "_a", render_pass=28, levels_of_detail=2, material_id=0)
            return kind, SimpleNamespace(draw_groups=3, meshes=[mesh], materials=[mat]), mask

        parts = [
            part("Windows", "glassLF", outer),
            part("InteriorWindows", "glassRFInt", inner),
            part("InteriorWindows", "glassCInt", inner),
            part("Windows", "glassLM", outer, 4),
            part("Windows", "glassRM", material("glass", outer.params.shader_name)),
        ]
        panels = fh4.insert_panels(parts, set())
        self.assertEqual(panels, {"glasslf": "glassLF_fh4", "glassrf": "glassRF_fh4", "glassc": "glassC_fh4"})
        for side in ("lf", "rf"):
            pos = "glass" + side
            name = panels[fh4.pane_position(pos + "small", "car_window")]
            self.assertEqual(fm.glass_name(name), pos)
            self.assertEqual(section_rule(name), ("side", (31, 32)))
            self.assertEqual(
                fh4.driver_binding("InteriorWindows", pos + "int", inner, name, "window"), (name, "window")
            )
        self.assertEqual(section_rule("glassLF")[0], "majority")

    def test_insert_vents_and_roofs_keep_exterior_damage_records(self):
        links = {"front": b"windscreen", "rear": b"rear"}
        for name, z, normal in (
            ("glassLM_fh4", 1, (0.68, 0, -0.73)),
            ("glassRM_fh4", 1, (-0.68, 0, -0.73)),
            ("glassC_fh4", -1, (0, -1, 0.04)),
        ):
            pt = (0, 0, z)
            if z > 0:
                self.assertEqual(glass.slot_for(name, pt, normal, "window"), ("side_rear", name.lower() + "/side_rear"))
            self.assertEqual(glass_link(links, name, [pt], [normal], b"fixed"), b"fixed")
            self.assertEqual(glass_link(links, "body", [pt], [normal], b"fixed"), links["front" if z > 0 else "rear"])

    def test_hood_tach_needle_binds_via_sibling_gauge_face_without_emitted_cover(self):
        # AMC_Rebel_70: tach_a_LODS0 on boneTach (child of boneHood) shares its
        # Modelbin with an int_gauges face on boneHood and an omitted gls_clear cover (#1304).
        transform = np.eye(4)
        transform[3, 1:3] = (0.6335, 0.9803)
        hood = SimpleNamespace(name="boneHood", parent_index=-1, transform=transform)
        tach = SimpleNamespace(name="boneTach", parent_index=0, transform=np.eye(4))
        needle = SimpleNamespace(
            name="tach_a_LODS0",
            bone_index=1,
            skinning_elements_count=0,
            levels_of_detail=3,
            material_id=0,
            render_pass=0x11,
        )
        face = SimpleNamespace(
            name="TachPod_a_LODS0|TachPod_label_a_LODS0",
            bone_index=0,
            skinning_elements_count=0,
            levels_of_detail=3,
            material_id=1,
            render_pass=0x38,
        )
        omitted_cover = SimpleNamespace(
            name="glassTachPod_a_LODS0",
            bone_index=0,
            skinning_elements_count=0,
            levels_of_detail=3,
            material_id=2,
            render_pass=0x1C,
        )
        needle_mat = material("needle_orange", "ch1emissive_difnorm")
        face_mat = material("int_gauges", "int_gauges")
        face_mat.params.parameters[fh4.DIFFUSE] = SimpleNamespace(path="amc_rebel_70_gauges_diff")
        cover_mat = material("gls_clear", "int_gls_ch1glossopacityemissive")
        model = SimpleNamespace(
            skeleton=SimpleNamespace(bones=[hood, tach]),
            meshes=[needle, face, omitted_cover],
            materials=[needle_mat, face_mat, cover_mat],
        )
        expected = ("hood", "bonehood", tuple(map(tuple, transform)))

        def bind(kind="Hood", section="body", part="tach", aero=None):
            return fh4._lid_bind(kind, section, "dsf_trim_art", model, needle, part=part, aero=aero)

        self.assertEqual(bind(), expected)
        # An omitted cover alone (without an emitted int_gauges face) never binds.
        model.meshes = [needle, omitted_cover]
        self.assertIsNone(bind())
        model.meshes = [needle, face, omitted_cover]
        # Non-Hood attachments (cockpit Dash/Gauges, Trunk) and non-tach parts stay unbound.
        for kind in ("Dash", "Gauges", "Trunk"):
            self.assertIsNone(bind(kind=kind), kind)
        self.assertIsNone(bind(part="tachpod"))
        # Active-aero tracks on either bone exclude the needle from static lid binding.
        for active in ("boneTach", "boneHood"):
            self.assertIsNone(bind(aero=SimpleNamespace(affected_bones={active})), active)
        self.assertEqual(bind(aero=SimpleNamespace(affected_bones={"boneWing"})), expected)
        # Guard sibling pass, LOD overlap, rigid parent, damage prefix and parent bone identity.
        face.render_pass = 0x09
        self.assertIsNone(bind())
        face.render_pass = 0x38
        face.levels_of_detail = 4
        self.assertIsNone(bind())
        face.levels_of_detail = 3
        face.skinning_elements_count = 1
        self.assertIsNone(bind())
        face.skinning_elements_count = 0
        face.name = "damageTachPod_a_LODS0"
        self.assertIsNone(bind())
        face.name = "TachPod_a_LODS0|TachPod_label_a_LODS0"
        hood.name = "root"
        self.assertIsNone(bind())
        hood.name = "boneHood"
        tach.parent_index = -1
        self.assertIsNone(bind())
