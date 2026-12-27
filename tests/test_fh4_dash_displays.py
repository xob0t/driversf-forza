"""Unit tests for FH4 fixed Dash digital display admission (#935 Part 8A)."""

import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import fh4
from dsfforza.formats import carbin


def _display_part(
    kind,
    *,
    part="gaugePod",
    shader="digitalgauge_clearcoat",
    bone_name="root",
    bone_index=0,
    skin=0,
    morph=0,
    draw_groups=3,
    xyz=None,
    uv=None,
    mat_name="digitalGauge",
):
    if xyz is None:
        xyz = np.array([[0.0, 0.8, 0.0], [0.1, 0.8, 0.0], [0.0, 0.9, 0.0]], dtype=float)
    if uv is None:
        uv = np.array([[0.25, 0.75], [0.5, 0.75], [0.25, 0.5]], dtype=float)
    mat = Obj(name=mat_name, params=Obj(shader_name=shader, parameters={}))
    mesh = Obj(
        name=part + "_a_LODS0",
        material_id=0,
        bone_index=bone_index,
        render_pass=0x11,
        levels_of_detail=2,
        vertex_layout_id=0,
        morph_weights_count=morph,
        skinning_elements_count=skin,
        scale=[1.0, 1.0, 1.0, 0.0],
    )
    model = Obj(
        draw_groups=draw_groups,
        attachment=(0, f"scene/interior/{kind.lower()}/{part.lower()}_a.modelbin"),
        meshes=[mesh],
        materials=[mat],
        transform=np.eye(4),
        skeleton=Obj(bones=[Obj(name=bone_name, transform=np.eye(4))]),
        vertex_layouts=[Obj(elements={"POSITION0": Obj(format=13)})],
        uvs=[uv],
        xyz=xyz,
        normal=(0.0, 0.0, 1.0),
        indices=np.array([0, 1, 2], dtype=np.int64),
    )
    return kind, model, 2, 0, False


def _fake_decode(model, _mesh, _shift=0):
    nrm = np.tile(np.asarray(model.normal, dtype=float), (len(model.xyz), 1))
    return model.xyz, nrm, 0, model.indices


def _fake_mesh_data(model, *_args, decoded=None, **_kwargs):
    xyz = decoded[0] if decoded is not None else model.xyz
    indices = decoded[3] if decoded is not None else model.indices
    points = [carbin.Vertex(tuple(p), (0.0, 0.0), (0.0, 0.0), model.normal) for p in xyz]
    return xyz, points, indices, False


def _read_displays(*parts, inputs=None, pivots=None, door_origin=None):
    wheels = [Obj(transform=np.eye(4)) for _ in range(4)]
    wheels[0].transform[3, :3] = (-0.8, 0.0, -1.3)
    wheels[1].transform[3, :3] = (0.8, 0.0, -1.3)
    wheels[2].transform[3, :3] = (-0.8, 0.0, 1.3)
    wheels[3].transform[3, :3] = (0.8, 0.0, 1.3)
    scene = Obj(part_wheels=Obj(models=wheels))
    sections, cabin = {}, {}
    sheets = Mock(private_gauge=None)
    pivots_dict = dict(pivots or {})
    with (
        patch.object(fh4.parts, "models", return_value=parts),
        patch.object(fh4.parts, "decode", side_effect=_fake_decode),
        patch.object(fh4.parts, "mesh_data", side_effect=_fake_mesh_data),
        patch.object(fh4.parts, "_door_origin", return_value=door_origin),
        patch.object(fh4.parts, "dial_bindings", return_value=pivots_dict),
    ):
        displays = fh4.read_parts(
            None,
            scene,
            (None, 1),
            None,
            sheets,
            sections,
            cabin,
            {},
            has_clips=False,
            hidden=(),
            inputs=inputs or {},
        )
    return displays, cabin


class DashDisplayAdmission(unittest.TestCase):
    def test_gauges_and_fixed_dash_admitted(self):
        for kind in ("Gauges", "Dash"):
            for shader in ("digitalgauge", "digitalgauge_clearcoat", "DigitalGauge_ClearCoat"):
                displays, cabin = _read_displays(_display_part(kind, shader=shader))
                self.assertEqual(len(displays), 1, (kind, shader))
                section, sub, uv, indices = displays[0]
                self.assertEqual(section, "interior")
                self.assertIs(sub, cabin["interior"].subsections[-1])
                self.assertEqual(uv.shape, (3, 2))
                np.testing.assert_array_equal(indices, np.array([0, 1, 2]))

    def test_gauges_and_dash_coexist_with_distinct_subsections_and_uvs(self):
        uv_gauges = np.array([[0.1, 0.2], [0.2, 0.2], [0.1, 0.3]], dtype=float)
        uv_dash = np.array([[0.7, 0.8], [0.8, 0.8], [0.7, 0.9]], dtype=float)
        displays, _ = _read_displays(
            _display_part("Gauges", part="gaugeCluster", uv=uv_gauges),
            _display_part("Dash", part="gaugePod", uv=uv_dash),
        )
        self.assertEqual(len(displays), 2)
        self.assertIsNot(displays[0][1], displays[1][1])
        np.testing.assert_array_equal(displays[0][2], uv_gauges)
        np.testing.assert_array_equal(displays[1][2], uv_dash)

    def test_steering_wheel_excluded_by_section_and_bone(self):
        # Rotating steering-wheel LEDs (FER_F430Scuderia_07, FER_FXX_05, ULT_EvolutionCoupe_15, ...)
        displays, _ = _read_displays(_display_part("Dash", part="steeringWheel", bone_name="boneSteeringWheelSpindle"))
        self.assertEqual(displays, [])
        # Even if named steeringWheel on root, section_name maps it to steering_wheel -> excluded.
        displays, _ = _read_displays(_display_part("Dash", part="steeringWheel", bone_name="root"))
        self.assertEqual(displays, [])
        # Interior-named meshes bound to boneSteeringWheelSpindle (RAE_Tachyon_19 nav, VW_94_IDR_18 gaugeCluster).
        for part in ("nav", "gaugeCluster"):
            displays, _ = _read_displays(_display_part("Dash", part=part, bone_name="boneSteeringWheelSpindle"))
            self.assertEqual(displays, [], part)

    def test_moving_skinned_morphed_and_oob_dash_bones_excluded(self):
        # Animated storage bone (BMW_Z8Bond_99), needle bones (CHE_CamaroIROCZ_90), skinning, morphs, OOB bone.
        cases = [
            {"part": "steeringWheelCustomButtons", "bone_name": "boneStorage_002"},
            {"part": "oilTemp", "bone_name": "boneoilTemps"},
            {"bone_name": "<root>"},
            {"bone_index": -1},
            {"bone_index": 1},
            {"skin": 2},
            {"morph": 1},
        ]
        for kwargs in cases:
            displays, _ = _read_displays(_display_part("Dash", **kwargs))
            self.assertEqual(displays, [], kwargs)

    def test_detached_dash_excluded(self):
        # Outside both track (|x| > 0.8) and wheelbase (|z| > 1.3).
        far_xyz = np.array([[2.0, 0.8, 3.0], [2.1, 0.8, 3.0], [2.0, 0.9, 3.0]], dtype=float)
        displays, cabin = _read_displays(_display_part("Dash", xyz=far_xyz))
        self.assertEqual(displays, [])
        self.assertEqual(cabin, {})

    def test_door_bound_dash_excluded(self):
        displays, _ = _read_displays(_display_part("Dash"), door_origin=Obj(bone="boneDoorLF"))
        self.assertEqual(displays, [])

    def test_dash_dial_needle_excluded(self):
        displays, cabin = _read_displays(
            _display_part("Dash", part="speedo"),
            inputs={"speedo": object()},
            pivots={"speedo": object()},
        )
        self.assertEqual(displays, [])
        self.assertIn("speedo_min", cabin)

    def test_exterior_only_and_other_kinds_excluded(self):
        # Exterior-only Dash mesh (no COCKPIT draw group) -> not a driver display.
        displays, _ = _read_displays(_display_part("Dash", draw_groups=1))
        self.assertEqual(displays, [])
        # Non-digital shader on Dash -> excluded.
        displays, _ = _read_displays(_display_part("Dash", shader="int_plastic"))
        self.assertEqual(displays, [])
        # Other cabin kinds stay excluded in Part 8A.
        for kind in ("CenterStack", "CenterConsole", "Doors", "Pillar"):
            displays, _ = _read_displays(_display_part(kind))
            self.assertEqual(displays, [], kind)


if __name__ == "__main__":
    unittest.main()
