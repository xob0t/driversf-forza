"""Passive CH1 cluster covers in the driver view (#1373)."""

import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

from tests import test_fh4_gauge_pods as pods

from dsfforza.convert import fh4


class ClusterGlass(unittest.TestCase):
    def setUp(self):
        self.cluster = pods.cover("Gauges")
        self.model = self.cluster[1]
        self.mesh = self.model.meshes[0]
        self.mat = self.model.materials[0]
        self.mat.params.shader_name = "int_gls_ch1glossopacityemissive"
        # REN_Clio200Cup_10, including the enabled light map on black UVs.
        self.model.vertex_layouts[0].elements["TEXCOORD0"] = Obj(format=35)
        self.mesh.uv_transforms = [((0.02890462, 0.00149529), (0.02941328, 0.00063235))]
        self.fields = self.mat.params.parameters = {
            421910975: Obj(value=(1.0, 1.0, 1.0, 1.0)),
            3255745165: Obj(value=0.019999999552965164),
            1870311506: Obj(value=False),
            1430086685: Obj(value=False),
            3103923862: Obj(value=False),
            200487307: Obj(value=True),
            763429556: Obj(value=(1.0, 1.0)),
            1156339763: Obj(
                path=r"Game:\Media\_library\textures\swatches\defaultch1_lite_562303fa-94b9-44d0-aa78-7cdd8845774c.swatchbin"
            ),
        }

    def binding(self, kind="Gauges", part="glassgaugecluster", *, render_pass=0x1C, tech="interior"):
        return fh4.driver_binding(
            kind, part, self.mat, "interior", tech, render_pass=render_pass, source=(self.model, self.mesh)
        )

    def test_clio_cover_changes_only_in_the_driver_view(self):
        self.assertEqual(pods.read(self.cluster), ["interior", "glass"])
        self.assertEqual(self.binding(), ("glassgaugecluster_fh4", "glass"))
        self.assertEqual(self.binding("Dash", "glassgaugepod"), ("glassgaugepod_fh4", "glass"))
        for kind, part in (
            ("Dash", "dashstructure"),
            ("Dash", "steeringwheel"),
            ("CenterStack", "glassgaugecluster"),
            ("Gauges", "gaugecluster"),
        ):
            self.assertEqual(self.binding(kind, part), ("interior", "interior"))
        for rp in (None, 0x11, 0x38, 0x3C):
            self.assertEqual(self.binding(render_pass=rp), ("interior", "interior"))
        for tech in ("chrome", "gauge_emissive", "detail_glass_clear"):
            self.assertEqual(self.binding(tech=tech), ("interior", tech))
        for shader in ("gls_ch1glossopacityemissive", "int_gls_ch2glossopacityemissive"):
            with patch.object(self.mat.params, "shader_name", shader):
                self.assertEqual(self.binding(), ("interior", "interior"))

    def test_passive_ranger_cover_and_opacity_domain(self):
        self.fields[200487307].value = False
        del self.fields[1156339763]
        for value in (0.0, 0.30000001192092896):
            self.fields[3255745165].value = value
            self.assertEqual(self.binding()[1], "glass")
        for value in (None, False, True, -0.01, 1.0, 1.1, float("nan"), float("inf"), "0.02"):
            self.fields[3255745165].value = value
            self.assertEqual(self.binding()[1], "interior")

    def test_incomplete_or_patterned_material_stays_opaque(self):
        for key in self.fields:
            with self.subTest(key=key), patch.dict(self.fields, {key: Obj()}):
                self.assertEqual(self.binding()[1], "interior")
                del self.fields[key]
                self.assertEqual(self.binding()[1], "interior")
        for key in (1870311506, 1430086685, 3103923862):
            with patch.dict(self.fields, {key: Obj(value=True)}):
                self.assertEqual(self.binding()[1], "interior")
        self.fields[421910975].value = (1, 0, 0, 1)
        self.assertEqual(self.binding()[1], "interior")

    def test_enabled_emission_requires_black_sample_across_the_draw(self):
        with patch.object(self.fields[1156339763], "path", "custom.swatchbin"):
            self.assertEqual(self.binding()[1], "interior")
        with patch.object(self.fields[763429556], "value", (1, 8)):
            self.assertEqual(self.binding()[1], "interior")
        with patch.object(self.model.vertex_layouts[0].elements["TEXCOORD0"], "format", 10):
            self.assertEqual(self.binding()[1], "interior")
        with patch.object(self.mesh, "uv_transforms", []):
            self.assertEqual(self.binding()[1], "interior")
        for uv in (
            ((0.0, 0.0), (0.5, 0.0)),
            ((0.0, 0.0), (26 / 256, 1 / 256)),
            ((0.0, 1.0), (0.03, 0.0)),
            ((0.0, 0.0), (0.03, 0.5)),
        ):
            self.mesh.uv_transforms = [uv]
            self.assertEqual(self.binding()[1], "interior")

    def test_moving_or_unverified_cover_cannot_use_the_chassis_link(self):
        self.assertEqual(
            fh4.driver_binding("Gauges", "glassgaugecluster", self.mat, "interior", "interior", render_pass=0x1C),
            ("interior", "interior"),
        )
        for field in ("skinning_elements_count", "morph_weights_count", "bone_index"):
            with patch.object(self.mesh, field, 1):
                self.assertEqual(self.binding()[1], "interior")
        self.model.skeleton.bones[0].name = "boneSteeringWheelSpindle"
        self.assertEqual(self.binding()[1], "interior")
