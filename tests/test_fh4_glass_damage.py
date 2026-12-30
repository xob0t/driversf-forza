"""FH4 breakable glass damage: hatch/lid ownership, rear doors, defroster suppression, frits & livery."""

from __future__ import annotations

import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from tests.test_damage import _plan
from tests.test_side_glass import _flat_quad, _lid_glass_plan, _quad, _section_from_tris

from dsfforza.convert import fh4, fh4_glass
from dsfforza.convert.damage.assign_map import _AssignMap
from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.side_glass import bind_panes
from dsfforza.convert.fh4.lids import LidSection, glass_lid_role
from dsfforza.convert.fh4.selection import defroster_overlay
from dsfforza.convert.forza2dsf.car import SceneInputs
from dsfforza.formats import carbin

CHASSIS = (0, 0)
HOOD = (4, 4)
BOOT = (5, 5)
GLASS_R = (0, 20)
DOOR_LF = (10, 11)
DOOR_LR = (12, 13)
DOOR_RR = (14, 15)


def _mat(name: str, shader: str, params: dict | None = None):
    return SimpleNamespace(name=name, params=SimpleNamespace(shader_name=shader, parameters=params or {}))


def _mesh(name: str, *, bone_index: int = 0, skin: int = 0, render_pass: int = 0x1C, lods: int = 2):
    return SimpleNamespace(
        name=name,
        bone_index=bone_index,
        skinning_elements_count=skin,
        morph_weights_count=0,
        render_pass=render_pass,
        levels_of_detail=lods,
        material_id=0,
    )


def _bone(name: str, *, parent_index: int = -1, transform=None):
    return SimpleNamespace(
        name=name,
        parent_index=parent_index,
        transform=np.eye(4) if transform is None else transform,
    )


def _draw(sections, section, bind, *, lod=1, tech="window"):
    points = [(0, 0, -1), (0, 1, -1), (1, 1, -1), (1, 0, -1)]
    vertices = [carbin.Vertex(p, (0, 0), (0, 0), (0, 0, -1)) for p in points]
    fh4.add(sections, section, lod, tech, vertices, np.array([0, 1, 2, 0, 2, 3]), lid_bind=bind)
    return sections[section].subsections[-1]


class HatchAndLidGlassBinding(unittest.TestCase):
    def test_glassr_and_frit_and_livery_on_bonetrunk_or_descendant_bind_to_role_5(self):
        xf = np.eye(4)
        xf[3, 1:3] = (1.17, -1.376)
        bones = [
            _bone("root", parent_index=-1),
            _bone("boneTrunk", parent_index=0, transform=xf),
            _bone("boneStorageR", parent_index=1),
        ]
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=bones))
        trunk_mesh = _mesh("trunk_a_LODS0", bone_index=1)
        glassr_mesh = _mesh("glassR_a_LODS0", bone_index=1)
        child_mesh = _mesh("glassR_a_LODS0", bone_index=2)
        livery_mesh = _mesh("glassRLivery_a_LODS0", bone_index=1)

        trunk_bind = fh4._lid_bind("Trunk", "trunk", "body_fh4", model, trunk_mesh, part="trunk")
        win_bind = fh4._lid_bind("Windows", "glassR", "window", model, glassr_mesh, part="glassr")
        frit_bind = fh4._lid_bind("Windows", "glassR", "black_glass", model, child_mesh, part="glassr")
        liv_bind = fh4._lid_bind("Windows", "body", "dsf_trim_art", model, livery_mesh, part="glassrlivery")

        self.assertEqual(win_bind, ("window", "bonetrunk", tuple(map(tuple, xf))))
        self.assertEqual(frit_bind, win_bind)
        self.assertEqual(liv_bind, win_bind)

        sections = {}
        _draw(sections, "trunk", trunk_bind, tech="body_fh4")
        sub_win = _draw(sections, "glassR", win_bind, tech="window")
        sub_frit = _draw(sections, "glassR", frit_bind, tech="black_glass")
        sub_liv = _draw(sections, "body", liv_bind, tech="dsf_trim_art")
        body = list(sections.values())

        bound = list(fh4.lid_accessories(body, body, 1))
        self.assertEqual(bound, [(sub_win, 5), (sub_frit, 5), (sub_liv, 5)])
        self.assertEqual(glass_lid_role(body, "glassR"), 5)

        # Full DamagePlan.assignment reassigns glassR window + frit + body livery to BOOT (role 5).
        plan = _plan(
            {CHASSIS: [(0, 0, 0)], BOOT: [(0, 0, -1)], GLASS_R: [(0, 0.5, -1)]}, {CHASSIS: 38, BOOT: 5, GLASS_R: 8}
        )
        plan.car = SimpleNamespace(body=body, scene=SceneInputs([], {}, []))
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan._assign, plan._members, plan.report, plan._host_cache, plan._grids = {}, {}, {}, {}, {}
        plan._nearest_pairs = lambda points, *_: [CHASSIS] * len(points)
        plan._nearest_pairs_arrays = lambda points, *_: [CHASSIS] * len(points)

        labels = plan.assignment(body, 1)
        self.assertEqual(labels.sub_pairs(id(sub_win)), {BOOT})
        self.assertEqual(labels.sub_pairs(id(sub_frit)), {BOOT})
        self.assertEqual(labels.sub_pairs(id(sub_liv)), {BOOT})
        # Kind-1 cabin_panes matches role 5 for glassRInt.
        self.assertEqual(fh4_glass.cabin_panes(plan, frozenset()), {"glassR": bytes((*BOOT, 0, 1))})
        # Rigid non-swinging trunk uses damage.bound(pair) (chassis slot, trunk panel index).
        rigid_plan = SimpleNamespace(
            car=SimpleNamespace(body=body),
            _first=lambda roles: BOOT if roles == (5,) else None,
            bound=lambda pair: (CHASSIS[0], pair[1]),
            panels_with=lambda _roles: [],
            swinging=set(),
        )
        self.assertEqual(fh4_glass.cabin_panes(rigid_plan, frozenset()), {"glassR": bytes((CHASSIS[0], BOOT[1], 0, 1))})
        # Mixed glassR (one boneTrunk pane + one un-boned root pane) fails closed.
        _draw(sections, "glassR", None, tech="window")
        self.assertIsNone(glass_lid_role(list(sections.values()), "glassR"))

    def test_reversed_lid_bone_binds_window_to_actual_owning_lid_role(self):
        # Like LAM_LP6704SV_10: hooda owns boneTrunk (role 4), so Windows/glasshood on boneTrunk gets role 4.
        xf = np.eye(4)
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=[_bone("boneTrunk", transform=xf)]))
        hood_bind = fh4._lid_bind("Hood", "hooda", "body_fh4", model, _mesh("hood_a", bone_index=0), part="hood")
        gh_bind = fh4._lid_bind(
            "Windows", "body", "window", model, _mesh("glassHood_a", bone_index=0), part="glasshood"
        )
        sections = {}
        _draw(sections, "hooda", hood_bind, tech="body_fh4")
        sub_gh = _draw(sections, "body", gh_bind, tech="window")
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [(sub_gh, 4)])

    def test_glassr_without_trunk_or_on_liftwindow_or_root_stays_on_role_8(self):
        bones = [
            _bone("root", parent_index=-1),
            _bone("boneTrunk", parent_index=0),
            _bone("boneLiftWindow", parent_index=0),
        ]
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=bones))
        # boneLiftWindow (Wrangler) and root never bind to boneTrunk.
        self.assertIsNone(
            fh4._lid_bind("Windows", "glassR", "window", model, _mesh("glassR_a", bone_index=0), part="glassr")
        )
        self.assertIsNone(
            fh4._lid_bind("Windows", "glassR", "window", model, _mesh("glassR_a", bone_index=2), part="glassr")
        )

        # Viper-style: glassR on boneTrunk, but no trunk section -> stays on role 8.
        win_bind = fh4._lid_bind("Windows", "glassR", "window", model, _mesh("glassR_a", bone_index=1), part="glassr")
        sections = {}
        sub_win = _draw(sections, "glassR", win_bind, tech="window")
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [])
        self.assertIsNone(glass_lid_role(body, "glassR"))

        plan = _plan({CHASSIS: [(0, 0, 0)], GLASS_R: [(0, 0.5, -1)]}, {CHASSIS: 38, GLASS_R: 8})
        plan.car = SimpleNamespace(body=body, scene=SceneInputs([], {}, []))
        plan.place = SimpleNamespace(dy=0.0, dz=0.0)
        plan._assign, plan._members, plan.report, plan._host_cache, plan._grids = {}, {}, {}, {}, {}
        labels = plan.assignment(body, 1)
        self.assertEqual(labels.sub_pairs(id(sub_win)), {GLASS_R})
        self.assertEqual(fh4_glass.cabin_panes(plan, frozenset()), {})

    def test_fixed_windscreen_and_banners_never_bind_to_hood(self):
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=[_bone("boneHood")]))
        for sec, part, tech in (
            ("glassF", "glassf", "frontwindow"),
            ("glassF", "glassf", "black_glass"),
            ("glassF_fh4", "glassf", "frontwindow"),
            ("body", "glassflivery", "dsf_trim_art"),
            ("body", "glassfliveryint", "dsf_trim_art"),
        ):
            self.assertIsNone(
                fh4._lid_bind("Windows", sec, tech, model, _mesh(part + "_a", bone_index=0), part=part),
                (sec, part, tech),
            )

    def test_trunk_spindle_trunkglass_binds_when_trunk_shares_spindle(self):
        xf = np.eye(4)
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=[_bone("boneTrunkSpindle", transform=xf)]))
        t_bind = fh4._lid_bind("Trunk", "trunk", "body_fh4", model, _mesh("trunk_a", bone_index=0), part="trunk")
        g_bind = fh4._lid_bind("Trunk", "body", "window", model, _mesh("trunkglass_a", bone_index=0), part="trunkglass")
        self.assertIsNotNone(t_bind)
        self.assertEqual(g_bind, t_bind)
        # Empty part name still rejected (preserving test_fh4_lids contract).
        self.assertIsNone(fh4._lid_bind("Trunk", "body", "chrome", model, _mesh("misc_a", bone_index=0), part=""))
        sections = {}
        _draw(sections, "trunk", t_bind, tech="body_fh4")
        sub_g = _draw(sections, "body", g_bind, tech="window")
        body = list(sections.values())
        self.assertEqual(list(fh4.lid_accessories(body, body, 1)), [(sub_g, 5)])

    def test_fh4_lid_embedded_glasst_binds_via_side_glass_bind_lid_glass(self):
        hood_tris = _flat_quad(-0.2, 0.2, 0.7, 0.6, 1.0)
        hood_win = _flat_quad(-0.2, 0.2, 0.7, 1.0, 1.4)
        roof_body = _flat_quad(-0.4, 0.4, 1.0, -0.4, 0.0)
        roof_win = _flat_quad(-0.4, 0.4, 1.0, 0.0, 0.3)
        hood_sec = _section_from_tris("hooda", [("body_fh4", hood_tris)])
        body_sec = _section_from_tris("body", [("body_fh4", roof_body)])
        glass_t = _section_from_tris("glassT", [("window", np.vstack((hood_win, roof_win)))])
        sections = [body_sec, hood_sec, glass_t]

        plan = _lid_glass_plan({CHASSIS: 38, HOOD: 4}, host_free=True)
        plan.car = SimpleNamespace(body=sections, scene=SceneInputs([], {}, []))
        assigned = plan.assignment(sections, 1)
        gt_sub = glass_t.subsections[0]
        self.assertEqual([assigned[id(gt_sub), k] for k in range(4)], [HOOD, HOOD, CHASSIS, CHASSIS])


class RearDoorPanesAndSideGlassFH4(unittest.TestCase):
    @staticmethod
    def _part(kind, name, shader, *, bone="boneDoorLR", x=-0.8, z=-0.5, mask=2):
        xf = np.eye(4)
        xf[3, 0] = x
        xf[3, 2] = z
        rig = SimpleNamespace(bones=[_bone(bone, transform=xf)])
        mesh = _mesh(name + "_a", bone_index=0, render_pass=0x1C, lods=mask)
        model = SimpleNamespace(
            attachment=(0, name + ".modelbin"),
            draw_groups=2 if kind == "InteriorWindows" else 1,
            meshes=[mesh],
            materials=[_mat("slot", shader)],
            skeleton=rig,
        )
        return kind, model, mask

    def test_rear_door_panes_and_swinging_panes_support_lr_lm_rr_rm(self):
        track = Mock()
        closed = np.array([0, 0, 0, 1])
        track.orientation.sample.side_effect = lambda t: np.array([0, 1, 0, 0]) if t else closed
        with patch.object(fh4, "motion", return_value=(1, track, None)) as motion:
            for pos, side, x in (
                ("glasslr", "LR", -0.8),
                ("glasslm", "LR", -0.8),
                ("glassrr", "RR", 0.8),
                ("glassrm", "RR", 0.8),
            ):
                bone = "boneDoor" + side
                door = self._part("Doors", "door" + side.lower(), "carpaint_standard", bone=bone, x=x)
                pane = self._part("Windows", pos, "car_window", bone=bone, x=x)
                inner = self._part("InteriorWindows", pos + "int", "car_window_interior", bone=bone, x=x)
                bindings = {}
                proved = fh4_glass.door_panes([door, pane, inner], set(), object(), bindings=bindings)
                self.assertEqual(proved, {pos})
                self.assertEqual(bindings[pos][0], bone)
                self.assertFalse(fh4_glass.front_inserts([door, pane], set()))
            self.assertEqual(motion.call_count, 4)

            # Wrong-side pivot (rear cargo barn door at x=0) is rejected.
            barn_door = self._part("Doors", "doorlr", "carpaint_standard", bone="boneDoorLR", x=0.0)
            barn_pane = self._part("Windows", "glasslr", "car_window", bone="boneDoorLR", x=0.0)
            barn_in = self._part("InteriorWindows", "glasslrint", "car_window_interior", bone="boneDoorLR", x=0.0)
            self.assertEqual(fh4_glass.door_panes([barn_door, barn_pane, barn_in], set(), object()), set())

        lr = SimpleNamespace(pair=DOOR_LR, part=22, record=SimpleNamespace(hinge=2))
        rr = SimpleNamespace(pair=DOOR_RR, part=23, record=SimpleNamespace(hinge=3))
        panels = {31: [], 32: [], 54: [lr], 55: [rr]}
        dmg = SimpleNamespace(panels_with=lambda roles: panels[roles[0]], swinging={DOOR_LR, DOOR_RR})
        self.assertEqual(
            fh4_glass.swinging_panes(dmg, {"glassLR", "glassRM"}),
            {"glassLR": DOOR_LR, "glassRM": DOOR_RR},
        )
        self.assertEqual(
            fh4_glass.cabin_panes(dmg, {"glassLM", "glassRR"}),
            {"glassLM": bytes((*DOOR_LR, 0, 1)), "glassRR": bytes((*DOOR_RR, 0, 1))},
        )

    def test_bind_panes_on_fh4_unifies_split_pane_and_preserves_skip_subs(self):
        box = Box((0.7, -0.4, -1.0), (0.8, 0.3, 0.0))
        plan = _lid_glass_plan({CHASSIS: 38, DOOR_LR: 54}, host_free=True)
        plan._hf_panel_boxes = {54: box}
        plan.swinging = {DOOR_LR}
        proved_glass = _quad(-0.5)
        split_glass = _quad(-1.2)
        sec = _section_from_tris("glassLR", [("window", proved_glass), ("window", split_glass)])
        s_proved, s_split = sec.subsections
        assigned = _AssignMap()
        # s_proved is in skip_subs on CHASSIS (must stay untouched even inside door box).
        assigned.set_sub_uniform(id(s_proved), CHASSIS, 2)
        # s_split is outside door box and split across DOOR_LR / CHASSIS -> must unify to CHASSIS.
        assigned[id(s_split), 0] = DOOR_LR
        assigned[id(s_split), 1] = CHASSIS
        counts = {"glassLR": Counter({CHASSIS: 3, DOOR_LR: 1})}
        bind_panes(plan, [sec], 1, {}, assigned, counts, skip_subs=frozenset({id(s_proved)}))
        self.assertEqual([assigned[id(s_proved), k] for k in range(2)], [CHASSIS, CHASSIS])
        self.assertEqual([assigned[id(s_split), k] for k in range(2)], [CHASSIS, CHASSIS])
        self.assertEqual(counts["glassLR"], {CHASSIS: 4})


class DefrosterSuppression(unittest.TestCase):
    def test_defroster_overlay_catches_all_fh4_defrost_paths_and_ignores_non_defrost_and_mocks(self):
        alpha_defrost = _mat(
            "25_defrostlines", "ch1_alphablend", {fh4.OPACITY: SimpleNamespace(path="defrostlines_001_opac")}
        )
        alpha_slot = _mat("deforosline", "ch1_alphablend", {fh4.OPACITY: SimpleNamespace(path="square_004_opac")})
        alpha_other = _mat("decal", "ch1_alphablend", {fh4.OPACITY: SimpleNamespace(path="blankwhite_diff")})
        cutout_mat = _mat(
            "defrost",
            "int_ch1_normdiffuseopacity",
            {
                fh4.OPACITY: SimpleNamespace(path="DefrostLines_002_opac"),
                fh4.HEATER_COLOUR: SimpleNamespace(value=(0.04, 0.024, 0.021, 1)),
                fh4.HEATER_USE_DIFFUSE: SimpleNamespace(value=False),
                fh4.HEATER_ZERO_DIFFUSE: SimpleNamespace(value=False),
                fh4.HEATER_USE_OPACITY: SimpleNamespace(value=True),
                fh4.HEATER_TILING: SimpleNamespace(value=(1, 1)),
            },
        )
        m1c = _mesh("glassr_a", render_pass=0x1C)
        m38 = _mesh("glassr_a", render_pass=0x38)

        self.assertTrue(defroster_overlay("Windows", "glassr", m1c, alpha_defrost))
        self.assertTrue(defroster_overlay("InteriorWindows", "glassrint", m1c, alpha_defrost))
        self.assertTrue(defroster_overlay("Windows", "glassf", m1c, alpha_defrost))
        self.assertTrue(defroster_overlay("Windows", "glasslr", m1c, alpha_defrost))
        self.assertTrue(defroster_overlay("Windows", "glassr", m1c, alpha_slot))
        self.assertTrue(defroster_overlay("Windows", "glassr", m38, cutout_mat))
        self.assertTrue(defroster_overlay("InteriorWindows", "glassrint", m38, cutout_mat))

        self.assertFalse(defroster_overlay("Doors", "wingmirrorr", m1c, alpha_defrost))
        self.assertFalse(defroster_overlay("Windows", "glassr", m1c, alpha_other))
        self.assertFalse(defroster_overlay("Windows", "glassr", m1c, _mat("gls", "car_window")))
        self.assertFalse(defroster_overlay("Windows", "glassr", m1c, Mock()))

    def test_read_parts_suppresses_defroster_while_preserving_glass_and_frit(self):
        rig = SimpleNamespace(bones=[_bone("boneTrunk")])
        m_win = _mesh("glassR_a_LODS0", bone_index=0, render_pass=0x1C, lods=2)
        m_frit = _mesh("glassR_a_LODS0", bone_index=0, render_pass=0x11, lods=2)
        m_frit.material_id = 1
        m_heat = _mesh("glassR_a_LODS0", bone_index=0, render_pass=0x1C, lods=2)
        m_heat.material_id = 2
        mats = [
            _mat("gls_window", "car_window"),
            _mat("blackglass", "int_simplediffuse"),
            _mat(
                "defrostlines_001",
                "ch1_alphablend",
                {
                    fh4.OPACITY: SimpleNamespace(path="defrostlines_001_opac"),
                    fh4.HEATER_MASK_ENABLED: SimpleNamespace(value=True),
                    fh4.HEATER_TILING: SimpleNamespace(value=(1.0, 1.0)),
                },
            ),
        ]
        model = SimpleNamespace(
            attachment=(0, "glassr_a.modelbin"),
            draw_groups=fh4.EXTERIOR | fh4.COCKPIT,
            meshes=[m_win, m_frit, m_heat],
            materials=mats,
            skeleton=rig,
        )
        scene = SimpleNamespace(part_wheels=SimpleNamespace(models=[]))
        tri = (np.zeros((3, 3)), [None] * 3, np.arange(3), False)
        sections, cabin = {}, {}
        with (
            patch.object(fh4.parts, "models", return_value=[("Windows", model, 2, 0, False)]),
            patch.object(fh4.parts, "mesh_data", return_value=tri),
        ):
            fh4.read_parts(
                None, scene, (0, 1), None, Mock(), sections, cabin, {}, has_clips=False, hidden=(), inputs={}
            )
        self.assertEqual([s.material for s in sections["glassR"].subsections], ["window", "black_glass"])
        self.assertTrue(all(isinstance(s, LidSection) for s in sections["glassR"].subsections))
        self.assertEqual([s.material for s in cabin["glassR"].subsections], ["window", "black_glass"])


if __name__ == "__main__":
    unittest.main()
