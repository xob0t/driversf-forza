"""FH4 PrimaryLights panel mapping, SecondaryLights splitting, bumper bay exclusions, and multi-panel lamp splitting."""

from __future__ import annotations

import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from dsfforza.convert import fh4, lights
from dsfforza.convert import generated_lights as gen
from dsfforza.convert.damage.host import section_rule
from dsfforza.convert.fh4.parts import _LightPanelTracker, _mesh_bone_name, _MeshPool, _secondary_family
from dsfforza.convert.forza2dsf import Placement
from dsfforza.formats import carbin, upvh


def _quad_pool(lo_x: float, hi_x: float, lo_y: float, hi_y: float, z: float) -> tuple[_MeshPool, np.ndarray]:
    xyz = np.array(
        [
            [lo_x, lo_y, z],
            [hi_x, lo_y, z],
            [hi_x, hi_y, z],
            [lo_x, hi_y, z],
        ],
        dtype=np.float64,
    )
    nrm = np.tile([0.0, 0.0, -1.0], (4, 1))
    uv = np.zeros((4, 2), dtype=np.float64)
    pool = _MeshPool((xyz, nrm, uv, uv, None), np.zeros((4, 2), dtype=bool))
    return pool, np.array([0, 1, 2, 0, 2, 3], dtype=np.int64)


def _add_quad(
    sections: dict[str, carbin.Section],
    name: str,
    lo_x: float,
    hi_x: float,
    lo_y: float,
    hi_y: float,
    z: float,
    *,
    lod: int = 1,
    tech: str = "body_fh4",
) -> carbin.SubSection:
    pool, idx = _quad_pool(lo_x, hi_x, lo_y, hi_y, z)
    fh4.add(sections, name, lod, tech, pool, idx, batch=True)
    return sections[name].subsections[-1]


def _model_mesh(bone: str = "root"):
    model = SimpleNamespace(skeleton=SimpleNamespace(bones=[SimpleNamespace(name=bone)]))
    mesh = SimpleNamespace(bone_index=0)
    return model, mesh


class PrimaryAndBaySectionMapping(unittest.TestCase):
    def test_primary_lights_headlight_parts_and_stems(self):
        cases = (
            ("PrimaryLights", "headlightlbulbs", None, None, "headlightL"),
            ("PrimaryLights", "headlightrbulbs", None, None, "headlightR"),
            ("PrimaryLights", "lenslhl", None, None, "headlightL"),
            ("PrimaryLights", "lensrhl", None, None, "headlightR"),
            ("PrimaryLights", "llenslhl", None, None, "headlightL"),
            ("PrimaryLights", "llensrhl", None, None, "headlightR"),
            ("PrimaryLights", "headlightlbulbs002", None, None, "headlightL"),
            ("PrimaryLights", "headlightrbulbs001", None, None, "headlightR"),
            ("PrimaryLights", "headlightlcustom", None, None, "headlightL"),
            ("PrimaryLights", "headlightrcustom", None, None, "headlightR"),
            ("PrimaryLights", "headlightlcover", None, None, "headlightL"),
            ("PrimaryLights", "headlightrcover", None, None, "headlightR"),
            ("PrimaryLights", "headlighr", None, None, "headlightR"),
            ("PrimaryLights", "incandescentl", None, "scene/Exterior/Lights/headlightlbulbs_a.modelbin", "headlightL"),
            ("PrimaryLights", "incandescentr", None, "scene/Exterior/Lights/headlightrbulbs_a.modelbin", "headlightR"),
            ("PrimaryLights", "lens", None, "scene/Exterior/Lights/lensrhl_a.modelbin", "headlightR"),
            ("PrimaryLights", "lensl", None, "scene/Exterior/Lights/glasslhl_a.modelbin", "headlightL"),
            ("PrimaryLights", "lensr", None, "scene/Exterior/Lights/glassrfl_a.modelbin", "body"),
            # LEGO F40 bilateral label inside glasslhl_a stays on body.
            (
                "PrimaryLights",
                "glassl",
                "glassL_label_a_LODS0|glassR_label_a_LODS0",
                "scene/Exterior/Lights/glasslhl_a.modelbin",
                "body",
            ),
            # Fog lights defer to geometric proximity in parts.py.
            ("PrimaryLights", "foglightl", None, "scene/Exterior/Lights/foglightl_a.modelbin", "body"),
            ("PrimaryLights", "glassrfl", None, "scene/Exterior/Lights/glassrfl_a.modelbin", "body"),
        )
        for kind, part, mesh_name, path, expected in cases:
            with self.subTest(part=part, path=path):
                self.assertEqual(
                    fh4.section_name(kind, part, mesh_name=mesh_name, attachment_path=path),
                    expected,
                )

    def test_articulated_popup_preserves_root_vs_bone_separation(self):
        root_model = SimpleNamespace(
            attachment=(0, "scene/Exterior/Lights/headlightlbulbs_a.modelbin"),
            skeleton=SimpleNamespace(bones=[SimpleNamespace(name="root")]),
        )
        mesh = SimpleNamespace(name="headlightLBulbs_a_LODS0", bone_index=0)
        self.assertEqual(
            fh4.section_for_mesh("PrimaryLights", "headlightlbulbs", root_model, mesh, {}, articulated=False),
            "headlightL",
        )
        # On a pop-up car, root-bone bulbs stay stationary on body; boneHeadlightL stays on headlightL.
        self.assertEqual(
            fh4.section_for_mesh("PrimaryLights", "headlightlbulbs", root_model, mesh, {}, articulated=True),
            "body",
        )
        popup_model = SimpleNamespace(
            attachment=(0, "scene/Exterior/Lights/headlightlbulbs_a.modelbin"),
            skeleton=SimpleNamespace(bones=[SimpleNamespace(name="boneHeadlightL", transform=np.eye(4))]),
        )
        self.assertEqual(
            fh4.section_for_mesh("PrimaryLights", "headlightlbulbs", popup_model, mesh, {}, articulated=False),
            "headlightL",
        )

    def test_stationary_bays_excluded_from_both_bumpers(self):
        bay_cases = (
            ("BumperF", "trunkbay", "scene/Exterior/BumperF/trunkbay_a.modelbin"),
            ("BumperF", "trunkbayf", "scene/Exterior/BumperF/trunkbayf_a.modelbin"),
            ("BumperF", "damage", "scene/Exterior/BumperF/trunkbay_a.modelbin"),
            ("BumperF", "storagerbay", "scene/Exterior/BumperF/storagerbay_a.modelbin"),
            ("BumperF", "enginebay", "scene/Exterior/BumperF/enginebay_a.modelbin"),
            ("BumperR", "trunkbay", "scene/Exterior/BumperR/trunkbay_a.modelbin"),
            ("BumperR", "trunkbaycustom", "scene/Exterior/BumperR/trunkbay_a.modelbin"),
            ("BumperR", "trunkbaylivery", "scene/Exterior/BumperR/trunkbay_a.modelbin"),
            ("BumperR", "storagerbay", "scene/Exterior/BumperR/storagerbay_a.modelbin"),
            ("BumperR", "enginebay", "scene/Exterior/BumperR/enginebay_a.modelbin"),
            ("BumperR", "damage", "scene/Exterior/BumperR/trunkbay_a.modelbin"),
        )
        for kind, part, path in bay_cases:
            with self.subTest(kind=kind, part=part):
                self.assertEqual(fh4.section_name(kind, part, attachment_path=path), "body")
        self.assertEqual(fh4.section_name("BumperF", "grille", attachment_path="BumperF/grille_a.modelbin"), "bumperFa")
        self.assertEqual(
            fh4.section_name("BumperR", "bumperrsidemarkerl", attachment_path="BumperR/bumperr_a.modelbin"),
            "bumperRa",
        )


class SectionRules(unittest.TestCase):
    def test_fh4_split_light_section_rules_and_xbox_preservation(self):
        self.assertEqual(section_rule("taillight_trunk"), ("fixed", (5, 124, 38)))
        self.assertEqual(section_rule("taillight_bumperR"), ("fixed", (36, 38)))
        self.assertEqual(section_rule("taillight_body"), ("fixed", (38,)))
        self.assertEqual(section_rule("frontlight_body_0"), ("fixed", (37, 38)))
        # Legacy/Xbox rules remain completely unchanged.
        self.assertEqual(section_rule("taillight"), ("majority", (5, 38, 36)))
        self.assertEqual(section_rule("taillightL"), ("majority", (5, 38, 36)))
        self.assertEqual(section_rule("taillightR"), ("majority", (5, 38, 36)))
        self.assertEqual(section_rule("glassLTL"), ("majority", (5, 38, 36)))
        self.assertEqual(section_rule("headlightL"), ("side", (50, 51)))


class LightPanelTrackerTests(unittest.TestCase):
    def test_primary_fog_routes_to_bumper_headlight_or_front_structure(self):
        sections: dict[str, carbin.Section] = {}
        tracker = _LightPanelTracker(has_clips=False)
        # Exterior reference surfaces: bumperFa low front, headlightL mid front, body rear-ish grille.
        _add_quad(sections, "bumperFa", -0.8, 0.8, 0.2, 0.45, -2.2)
        _add_quad(sections, "headlightL", -0.8, -0.5, 0.65, 0.85, -2.1)
        _add_quad(sections, "body", -0.4, 0.4, 0.55, 0.80, -1.9)

        # Fog light housing + bulb overlapping inside bumperFa -> routes to bumperFa.
        fog_h = _add_quad(sections, "body", -0.7, -0.55, 0.28, 0.38, -2.21, lod=1, tech="fogwhite")
        fog_b = _add_quad(sections, "body", -0.68, -0.57, 0.30, 0.36, -2.205, lod=1, tech="fogwhite")
        fog_c = _add_quad(sections, "body", -0.7, -0.55, 0.28, 0.38, -2.21, lod=3, tech="fogwhite")
        # Inner lens misnamed lenslfl sitting inside headlightL (BMW M4 pattern) -> routes to headlightL.
        hl_lens = _add_quad(sections, "body", -0.75, -0.55, 0.70, 0.80, -2.101, lod=1, tech="detail_glass_fh4")
        # Grille-mounted fog light sitting on body -> routes to frontlight_body_0.
        grille_fog = _add_quad(sections, "body", -0.2, -0.05, 0.62, 0.72, -1.905, lod=1, tech="fogwhite")
        # Roof light stays on body.
        roof_fog = _add_quad(sections, "body", -0.3, 0.3, 1.5, 1.6, 0.0, lod=1, tech="fogwhite")

        model, mesh = _model_mesh("root")
        for sub, part in (
            (fog_h, "foglightl"),
            (fog_b, "foglightlbulbs"),
            (fog_c, "foglightl"),
            (hl_lens, "lenslfl"),
            (grille_fog, "foglightl"),
            (roof_fog, "rooflights"),
        ):
            tracker.record("PrimaryLights", "body", part, model, mesh, [sub])
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()

        tracker.bind(sections)
        self.assertEqual(len([s for s in sections["bumperFa"].subsections if s.material == "fogwhite"]), 3)
        self.assertEqual(len([s for s in sections["headlightL"].subsections if s.material == "detail_glass_fh4"]), 1)
        self.assertIn("frontlight_body_0", sections)
        self.assertEqual(len(sections["frontlight_body_0"].subsections), 1)
        # Roof light remained on body alongside the body reference quad.
        self.assertEqual(len(sections["body"].subsections), 2)

    def test_popup_car_never_routes_root_primary_lights_onto_headlight_pods(self):
        sections: dict[str, carbin.Section] = {}
        tracker = _LightPanelTracker(has_clips=True)
        _add_quad(sections, "headlightL", -0.8, -0.5, 0.65, 0.85, -2.1)
        _add_quad(sections, "body", -0.8, -0.5, 0.65, 0.85, -2.0)
        sub = _add_quad(sections, "body", -0.75, -0.55, 0.70, 0.80, -2.099, lod=1, tech="oldhead")
        model, mesh = _model_mesh("root")
        tracker.record("PrimaryLights", "body", "foglightl", model, mesh, [sub])
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()
        tracker.bind(sections)
        self.assertEqual(len(sections["headlightL"].subsections), 1)
        self.assertIn("frontlight_body_0", sections)

    def test_secondary_lights_split_across_trunk_bumper_and_body_with_coarse_inheritance(self):
        sections: dict[str, carbin.Section] = {}
        tracker = _LightPanelTracker(has_clips=False)
        trunk_sub = _add_quad(sections, "trunk", -0.45, 0.45, 0.60, 0.95, 2.15)
        _add_quad(sections, "bumperRa", -0.85, 0.85, 0.20, 0.48, 2.20)
        _add_quad(sections, "body", -0.85, -0.50, 0.60, 0.95, 2.12)
        m_trunk, mesh_trunk = _model_mesh("boneTrunk")
        m_root, mesh_root = _model_mesh("root")
        tracker.record("Trunk", "trunk", "trunk", m_trunk, mesh_trunk, [trunk_sub])

        # Inner taillight on boneTrunk at LOD 1, plus collapsed root-bone draw at LOD 4 (VW Golf R pattern).
        inner_l1 = _add_quad(sections, "taillight", -0.40, -0.10, 0.70, 0.85, 2.16, lod=1, tech="drlred")
        inner_l4 = _add_quad(sections, "taillight", -0.40, -0.10, 0.70, 0.85, 2.16, lod=4, tech="drlred")
        # Outer taillight on root next to body quarter.
        outer_l1 = _add_quad(sections, "taillight", -0.82, -0.55, 0.70, 0.85, 2.13, lod=1, tech="drlred")
        # Lower bumper reflector/reverse light on root inside bumperRa.
        lower_l1 = _add_quad(sections, "taillight", -0.70, -0.45, 0.28, 0.36, 2.21, lod=1, tech="reverse_light")

        tracker.record("SecondaryLights", "taillight", "taillightl", m_trunk, mesh_trunk, [inner_l1])
        tracker.record("SecondaryLights", "taillight", "taillightl", m_root, mesh_root, [inner_l4, outer_l1])
        tracker.record("SecondaryLights", "taillight", "foglightlr", m_root, mesh_root, [lower_l1])
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()

        tracker.bind(sections)
        self.assertNotIn("taillight", sections)
        self.assertEqual(len(sections["taillight_trunk"].subsections), 2)
        self.assertEqual(len(sections["taillight_body"].subsections), 1)
        self.assertEqual(len(sections["taillight_bumperR"].subsections), 1)

    def test_bone_trunk_without_trunk_section_falls_back_to_voronoi_bumper(self):
        # MCL_P1_13 pattern: SecondaryLights bound to boneTrunk when car has no trunk section.
        sections: dict[str, carbin.Section] = {}
        tracker = _LightPanelTracker(has_clips=False)
        _add_quad(sections, "bumperRa", -0.85, 0.85, 0.45, 0.75, 2.20)
        _add_quad(sections, "body", -0.85, 0.85, 0.90, 1.15, 1.80)
        tl = _add_quad(sections, "taillight", -0.70, -0.30, 0.55, 0.65, 2.205, lod=1, tech="drlred")
        m_trunk, mesh_trunk = _model_mesh("boneTrunk")
        tracker.record("SecondaryLights", "taillight", "taillightl", m_trunk, mesh_trunk, [tl])
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()
        tracker.bind(sections)
        self.assertNotIn("taillight_trunk", sections)
        self.assertEqual(len(sections["taillight_bumperR"].subsections), 1)

    def test_secondary_family_checks_multi_char_suffixes_before_bare_l(self):
        cases = (
            ("glassrtl", "r"),
            ("lensrtl", "r"),
            ("glassctl", "c"),
            ("lensctl", "c"),
            ("glasscfl", "c"),
            ("glasscrl", "c"),
            ("glassbctl", "c"),
            ("glassltl", "l"),
            ("lensltl", "l"),
            ("taillightrbulbs", "r"),
            ("taillightlbulbs", "l"),
            ("taillightcbulbs", "c"),
            ("taillightl", "l"),
            ("taillightr", "r"),
            ("taillightc", "c"),
        )
        for part, expected in cases:
            with self.subTest(part=part):
                self.assertEqual(_secondary_family(part), expected)

    def test_secondary_overlapping_l_and_r_merge_into_same_assembly(self):
        # AUD_RS7_13 pattern: taillightRBulbs_a authored unmirrored inside the left
        # upper taillight must merge with overlapping taillightL instead of voting
        # independently onto taillight_bumperR.
        sections: dict[str, carbin.Section] = {}
        tracker = _LightPanelTracker(has_clips=False)
        _add_quad(sections, "body", -0.80, -0.50, 0.72, 0.90, 2.12)
        _add_quad(sections, "bumperRa", -0.80, -0.50, 0.30, 0.68, 2.15)
        tl_l = _add_quad(sections, "taillight", -0.75, -0.55, 0.69, 0.85, 2.13, lod=1, tech="drlred")
        # Small unmirrored R bulb overlaps tl_l's 3D AABB at its bottom edge (nearer bumperRa if voted alone).
        tl_r_bulb = _add_quad(sections, "taillight", -0.70, -0.60, 0.685, 0.70, 2.13, lod=1, tech="drlred")
        m_root, mesh_root = _model_mesh("root")
        tracker.record("SecondaryLights", "taillight", "taillightl", m_root, mesh_root, [tl_l])
        tracker.record("SecondaryLights", "taillight", "taillightrbulbs", m_root, mesh_root, [tl_r_bulb])
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()
        tracker.bind(sections)
        self.assertNotIn("taillight_bumperR", sections)
        self.assertEqual(len(sections["taillight_body"].subsections), 2)

    def test_lego_bilateral_primary_label_stays_on_body(self):
        # LEG_F40_19 pattern: glassL_label_a_LODS0|glassR_label_a_LODS0 must stay on body.
        sections: dict[str, carbin.Section] = {}
        tracker = _LightPanelTracker(has_clips=False)
        _add_quad(sections, "headlightL", -0.8, -0.5, 0.65, 0.85, -2.1)
        _add_quad(sections, "body", -0.8, 0.8, 0.55, 0.85, -2.0)
        label_sub = _add_quad(sections, "body", -0.75, 0.75, 0.70, 0.80, -2.101, lod=1, tech="body_fh4")
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=[SimpleNamespace(name="root")]))
        mesh = SimpleNamespace(name="glassL_label_a_LODS0|glassR_label_a_LODS0", bone_index=0)
        tracker.record("PrimaryLights", "body", "glassl", model, mesh, [label_sub])
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()
        tracker.bind(sections)
        self.assertEqual(len(sections["headlightL"].subsections), 1)
        self.assertEqual(len(sections["body"].subsections), 2)

    def test_mesh_bone_name_handles_mock_objects(self):
        self.assertEqual(_mesh_bone_name(Mock(), Mock()), "root")


def _mini_upvh_with_trunk() -> bytes:
    """Minimal valid UPVH with root, chassis (38), trunk (5), and two donor light leaves."""
    from tests.test_generated_lights import hierarchy

    return hierarchy()


class MultiPanelLampSplitting(unittest.TestCase):
    def _make_split_fixture(self, *, is_fh4: bool, coarse_only: bool = False):
        sections: dict[str, carbin.Section] = {}
        # Two quads 1 cm apart on the rear left (within CLUSTER_GAP=0.2m): one on trunk, one on body.
        sub_body = _add_quad(sections, "taillight_body", -0.70, -0.51, 0.70, 0.80, 2.10, lod=1, tech="drlred")
        sub_trunk = _add_quad(
            sections,
            "taillight_trunk",
            -0.50,
            -0.30,
            0.70,
            0.80,
            2.10,
            lod=3 if coarse_only else 1,
            tech="drlred",
        )
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()

        body_list = list(sections.values())
        place = Placement(0.0, 0.0)
        plan = lights.LampPlan.build(body_list, place, 0.0, fh1=False)
        self.assertEqual(len(plan.drawn_lamps()), 1)

        data = _mini_upvh_with_trunk()
        h = upvh.parse(data)
        rec_body = h.records[1]
        rec_trunk = h.records[4]
        p_body = SimpleNamespace(records=[rec_body], record=rec_body, part=0)
        p_trunk = SimpleNamespace(records=[rec_trunk], record=rec_trunk, part=1)
        pair_body = (max(rec_body.slot, 0), rec_body.model)
        pair_trunk = (max(rec_trunk.slot, 0), rec_trunk.model)
        assign_map = {
            (id(sub_body), 0): pair_body,
            (id(sub_body), 1): pair_body,
            (id(sub_trunk), 0): pair_trunk,
            (id(sub_trunk), 1): pair_trunk,
        }
        car = SimpleNamespace(body=body_list, scene=object() if is_fh4 else None)
        dmg = SimpleNamespace(
            car=car,
            place=place,
            panels={pair_body: p_body, pair_trunk: p_trunk},
            assignment=lambda _secs, _lod: assign_map,
        )
        return plan, data, dmg, gen.identity(rec_body), gen.identity(rec_trunk)

    def test_splits_fh4_lamp_spanning_trunk_and_body_into_two_owned_entries(self):
        plan, data, dmg, id_body, id_trunk = self._make_split_fixture(is_fh4=True)
        entries, reason = gen.assign(plan, data, dmg)
        self.assertIsNone(reason)
        self.assertEqual(len(entries), 2)
        self.assertEqual({e.parent for e in entries}, {id_body, id_trunk})
        rebuilt = gen.rebuild(data, entries)
        gen.verify(rebuilt, entries)

    def test_preserves_xbox_cars_unchanged_without_splitting(self):
        plan, _, dmg, _, _ = self._make_split_fixture(is_fh4=False)
        self.assertEqual(gen.parents(plan, dmg), {plan.drawn_lamps()[0].key: None})
        gen._split_by_damage_panel(plan, dmg)
        self.assertEqual(len(plan.drawn_lamps()), 1)

    def test_does_not_split_coarse_lod_only_panel_disagreement(self):
        plan, _, dmg, _, _ = self._make_split_fixture(is_fh4=True, coarse_only=True)
        gen._split_by_damage_panel(plan, dmg)
        self.assertEqual(len(plan.drawn_lamps()), 1)

    def test_respects_max_lights_cap_and_coincident_flare_guard(self):
        # Coincident geometry on two panels must never split into duplicate flare coordinates.
        sections: dict[str, carbin.Section] = {}
        sub_a = _add_quad(sections, "taillight_body", -0.60, -0.40, 0.70, 0.80, 2.10, lod=1, tech="drlred")
        sub_b = _add_quad(sections, "taillight_trunk", -0.60, -0.40, 0.70, 0.80, 2.10, lod=1, tech="drlred")
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()
        body_list = list(sections.values())
        place = Placement(0.0, 0.0)
        plan = lights.LampPlan.build(body_list, place, 0.0, fh1=False)
        data = _mini_upvh_with_trunk()
        h = upvh.parse(data)
        rec_body, rec_trunk = h.records[1], h.records[4]
        pair_body = (max(rec_body.slot, 0), rec_body.model)
        pair_trunk = (max(rec_trunk.slot, 0), rec_trunk.model)
        dmg = SimpleNamespace(
            car=SimpleNamespace(body=body_list, scene=object()),
            place=place,
            panels={
                pair_body: SimpleNamespace(records=[rec_body], record=rec_body, part=0),
                pair_trunk: SimpleNamespace(records=[rec_trunk], record=rec_trunk, part=1),
            },
            assignment=lambda _secs, _lod: {
                (id(sub_a), 0): pair_body,
                (id(sub_a), 1): pair_body,
                (id(sub_b), 0): pair_trunk,
                (id(sub_b), 1): pair_trunk,
            },
        )
        gen._split_by_damage_panel(plan, dmg)
        self.assertEqual(len(plan.drawn_lamps()), 1)
        # Ensure UPVH binary header check still works cleanly.
        self.assertEqual(struct.unpack_from("<4s", data, 0)[0], b"AWHF")

    def test_blocks_coincident_split_head_lamps_before_daytime_promotion(self):
        # Two coincident HEAD (0x01) quads on distinct front panels do not flare until
        # set_daytime promotes them to HEAD_DAYTIME (0x1D); _split_by_damage_panel must
        # probe provisional daytime promotion so they never split and collide in UPVH.
        sections: dict[str, carbin.Section] = {}
        sub_a = _add_quad(sections, "headlightL", -0.60, -0.40, 0.70, 0.80, -2.10, lod=1, tech="oldhead")
        sub_b = _add_quad(sections, "bumperFa", -0.60, -0.40, 0.70, 0.80, -2.10, lod=1, tech="oldhead")
        for sec in sections.values():
            sec.lod_vertices = sec.lod_vertices.finish()
            sec.lod0_vertices = sec.lod0_vertices.finish()
        body_list = list(sections.values())
        place = Placement(0.0, 0.0)
        plan = lights.LampPlan.build(body_list, place, 0.0, fh1=False)
        self.assertEqual(len(plan.drawn_lamps()), 1)
        self.assertFalse(plan.drawn_lamps()[0].daytime)

        data = _mini_upvh_with_trunk()
        h = upvh.parse(data)
        rec_a, rec_b = h.records[2], h.records[3]
        pair_a = (max(rec_a.slot, 0), rec_a.model)
        pair_b = (max(rec_b.slot, 0), rec_b.model)
        dmg = SimpleNamespace(
            car=SimpleNamespace(body=body_list, scene=object()),
            place=place,
            panels={
                pair_a: SimpleNamespace(records=[rec_a], record=rec_a, part=0),
                pair_b: SimpleNamespace(records=[rec_b], record=rec_b, part=1),
            },
            assignment=lambda _secs, _lod: {
                (id(sub_a), 0): pair_a,
                (id(sub_a), 1): pair_a,
                (id(sub_b), 0): pair_b,
                (id(sub_b), 1): pair_b,
            },
        )
        gen._split_by_damage_panel(plan, dmg)
        self.assertEqual(len(plan.drawn_lamps()), 1)
        # Ensure provisional daytime probe did not mutate the unsplit lamp.
        self.assertFalse(plan.drawn_lamps()[0].daytime)


if __name__ == "__main__":
    unittest.main()
