"""Driver-only Dash glass and coincident cluster covers (#1006)."""

import unittest
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import fh4, glass
from dsfforza.convert.forza2dsf.vertices import glass_link
from dsfforza.formats import carbin


def cover(kind, *, x=0.0):
    part = "glassGaugePod" if kind == "Dash" else "glassGaugeCluster"
    mat = Obj(
        name="ID13_gls_clear",
        params=Obj(
            shader_name="int_simpleglass", parameters={k: Obj(value=v) for k, v in fh4.CLEAR_GAUGE_GLASS.items()}
        ),
    )
    mesh = Obj(
        name=part + "_a",
        material_id=0,
        bone_index=0,
        render_pass=0x1C,
        levels_of_detail=2,
        vertex_layout_id=0,
        morph_weights_count=0,
        skinning_elements_count=0,
        scale=[1.0, 1.0, 1.0, 0.0],
    )
    model = Obj(
        draw_groups=3,
        meshes=[mesh],
        materials=[mat],
        transform=np.eye(4),
        skeleton=Obj(bones=[Obj(name="root", transform=np.eye(4))]),
        vertex_layouts=[Obj(elements={"POSITION0": Obj(format=13)})],
        xyz=np.array([[x, 0, 0], [x, 1, 0], [x, 0, 1.0]]),
        normal=(1, 0, 0),
        indices=np.arange(3),
    )
    return kind, model, 2, 0, False


def geometry(model, *_args, **_kwargs):
    points = [carbin.Vertex(tuple(p), (0, 0), (0, 0), model.normal) for p in model.xyz]
    return model.xyz, points, model.indices, False


def read(*parts):
    scene = Obj(part_wheels=Obj(models=[Obj(transform=np.eye(4)), Obj(transform=np.eye(4))]))
    scene.part_wheels.models[0].transform[3, 0] = -1
    scene.part_wheels.models[1].transform[3, 0] = 1
    sections, cabin = {}, {}
    with (
        patch.object(fh4.parts, "models", return_value=parts),
        patch.object(fh4.parts, "mesh_data", side_effect=geometry),
    ):
        fh4.read_parts(None, scene, (None, 1), None, Mock(), sections, cabin, {}, has_clips=False, hidden=(), inputs={})
    return [sub.material for group in (sections, cabin) for sec in group.values() for sub in sec.subsections]


class GaugePod(unittest.TestCase):
    def test_only_exact_driver_pass_changes(self):
        dash = cover("Dash")
        self.assertEqual(read(dash), ["interior", "glass"])
        mat = dash[1].materials[0]
        for key in fh4.CLEAR_GAUGE_GLASS:
            with patch.dict(mat.params.parameters, {key: Obj(value=0)}):
                self.assertEqual(read(dash), ["interior", "interior"])
        mat.name = "gls_clear"
        self.assertEqual(read(dash), [])
        mat.name = "clear_glass|gaugepod_a"
        self.assertEqual(read(dash), ["detail_glass_clear", "detail_glass_clear"])
        mat.name = "ID13_gls_clear"
        with patch.object(mat.params, "shader_name", "w_int_simpleglass"):
            self.assertEqual(read(dash), ["interior", "interior"])
        dash[1].meshes[0].render_pass = 0x11
        self.assertEqual(read(dash), ["interior", "interior"])

    def test_pod_keeps_the_chassis_link(self):
        mat = cover("Dash")[1].materials[0]
        name, draw = fh4.driver_binding("Dash", "glassgaugepod", mat, "interior", "interior", render_pass=0x1C)
        self.assertIn("/lamp/", glass.slot_for(name, (1, 0, 1), (0, 0, 1), draw)[1])
        self.assertEqual(glass_link({"front": b"wind"}, name, [(1, 0, 1)], [(0, 0, 1)], b"body"), b"body")

    def test_only_an_emitted_cluster_can_replace_a_pod(self):
        dash = cover("Dash")
        cluster = cover("Gauges")
        for parts in ((dash, cluster), (cluster, dash)):
            self.assertEqual(read(*parts), ["interior", "interior", "glass"])
        cluster[1].draw_groups = 1
        self.assertEqual(read(cluster, dash), ["interior", "interior", "glass"])
        cluster[1].draw_groups = 3
        with patch.object(cluster[1], "indices", np.array([], dtype=int)):
            self.assertEqual(read(cluster, dash), ["interior", "glass"])
        cluster[1].materials[0].name = "gls_clear"
        self.assertEqual(read(cluster, dash), ["interior", "glass"])

    def test_source_cells_must_overlap_at_every_index(self):
        cluster = cover("Gauges")
        # Two unit SNORM scales give half a step each.
        edge = 1 / 32767
        self.assertEqual(read(cluster, cover("Dash", x=edge)), ["interior", "interior", "glass"])
        for step in (np.nextafter(edge, np.inf), 0.5):
            self.assertEqual(read(cluster, cover("Dash", x=step)), ["interior", "interior", "glass", "glass"])
        dash = cover("Dash")
        dash[1].meshes[0].scale = [2.0, 0.5, 1.0, 0.0]
        dash[1].xyz[-1, 1] = edge
        self.assertEqual(read(cluster, dash), ["interior", "interior", "glass", "glass"])

    def test_shared_positions_alone_are_insufficient(self):
        cluster = cover("Gauges")
        for field, value in (("normal", (-1, 0, 0)), ("indices", np.array([0, 2, 1]))):
            dash = cover("Dash")
            setattr(dash[1], field, value)
            self.assertEqual(read(cluster, dash), ["interior", "interior", "glass", "glass"])
        dash = cover("Dash")
        dash[1].transform[3, 0] = 1
        self.assertEqual(read(cluster, dash), ["interior", "interior", "glass", "glass"])

    def test_only_unmodified_snorm_grids_can_match(self):
        cluster, dash = cover("Gauges"), cover("Dash")
        model = cluster[1]
        for obj, field, value in (
            (model.skeleton.bones[0], "transform", np.diag([-1, 1, 1, 1])),
            (model.skeleton.bones[0], "name", "boneSpeed"),
            (model.meshes[0], "bone_index", -1),
            (model.meshes[0], "bone_index", 1),
            (model.meshes[0], "skinning_elements_count", 1),
            (model.meshes[0], "morph_weights_count", 1),
            (model.vertex_layouts[0].elements["POSITION0"], "format", 2),
        ):
            with patch.object(obj, field, value):
                self.assertEqual(read(cluster, dash), ["interior", "interior", "glass", "glass"])

    def test_ch2_gloss_opacity_emissive_cluster_and_pod_covers(self):
        # #1029: gls_ch2glossopacityemissive (pass 0x3c) with CLEAR_GAUGE_GLASS_CH2
        # on Gauges/glassgaugecluster (Baja Truck, Blower, Nova SS) and Dash/glassgaugepod
        # (EAE Speedster) maps to driver-only glass while exterior stays interior.
        for kind in ("Gauges", "Dash"):
            item = cover(kind)
            item[1].meshes[0].render_pass = 0x3C
            mat = item[1].materials[0]
            mat.name = "glass_clear|glassgaugecluster_a" if kind == "Gauges" else "plastic_lgl"
            mat.params.shader_name = "gls_ch2glossopacityemissive"
            # Include unread CB0[0][2..3] scalars and TXMP entries matching stock FH4 materials.
            mat.params.parameters = {
                **{k: Obj(value=v) for k, v in fh4.CLEAR_GAUGE_GLASS_CH2.items()},
                745336678: Obj(value=1.0),
                2839033447: Obj(value=2.2282609939575195),
                3248323409: Obj(value=True),
                99535750: Obj(path="Game:\\Media\\cars\\_library\\textures\\mudfx.swatchbin"),
            }
            self.assertEqual(read(item), ["interior", "glass"])
            # Unread CB0[0][3].x flag (False on CHE_NovaSS_69) must not block classification.
            mat.params.parameters[3248323409] = Obj(value=False)
            self.assertEqual(read(item), ["interior", "glass"])
            # Mutating any shader-read CB0[0][0..1] parameter or pass rejects glass classification.
            for key in fh4.CLEAR_GAUGE_GLASS_CH2:
                with patch.dict(mat.params.parameters, {key: Obj(value=0.0)}):
                    self.assertEqual(read(item), ["interior", "interior"])
            item[1].meshes[0].render_pass = 0x1C
            self.assertEqual(read(item), ["interior", "interior"])
            item[1].meshes[0].render_pass = 0x11
            self.assertEqual(read(item), ["interior", "interior"])
