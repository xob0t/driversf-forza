"""Regression tests for the gloss materials: Forza's specular and reflection on trims and
rims (fm.gloss_params) drawn with copies of the host Lights material
(dsf_materials.GlossMaterial), on synthetic data (no game or Forza files).
research/forza-materials.md, "Gloss: Forza's specular and reflection on trims and rims".

    uv run python tests/test_gloss.py     # or every test: uv run python -m tests
"""

from __future__ import annotations

import struct
import unittest
from pathlib import Path
from unittest import mock

from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import forza2dsf, trim_art
from dsfforza.convert import forza_materials as fm
from dsfforza.formats import carbin
from dsfforza.formats.chnk import Entry


class ForzaGloss(unittest.TestCase):
    def test_defaults_and_overrides(self):
        g = fm.gloss_params({}, "misc")
        self.assertEqual((g.specular, g.power, g.fresnel_scalar, g.cube), (0.2, 20.0, 0.1, 1.0))
        self.assertAlmostEqual(g.f0, (0.65 / 2.65) ** 2)
        # the Cougar Eliminator's own misc: a broad satin sheen
        cougar = {"misc": {"SpecularAmount": 0.5, "SpecularPower": 5.0, "FresnelScalar": 0.2, "FresnelIndex": 2.3}}
        g = fm.gloss_params(cougar, "MISC")
        self.assertEqual((g.specular, g.power, g.fresnel_scalar), (0.5, 5.0, 0.2))
        self.assertAlmostEqual(g.reflection, 0.2)
        # trim_art's subsections keep their source technique's gloss
        self.assertEqual(fm.gloss_params(cougar, "dsf_trim_detail@0.2~misc"), g)
        # techniques without a specular or a reflection in Forza
        self.assertIsNone(fm.gloss_params({}, "black"))
        self.assertIsNone(fm.gloss_params({}, "wheel_black"))
        self.assertEqual(fm.gloss_params({}, "frame").specular, 0.0)
        self.assertEqual(fm.gloss_params({}, "frame").reflection, 0.0)
        # chrome: the cube map at every angle, no specular
        chrome = fm.gloss_params({}, "chrome_rim")
        self.assertIsNone(chrome.fresnel_scalar)
        # Tire/Normal.xml's chrome_rim_V2 (#424): CubeScale 0.75, ChromeDiffuseScale 0.1
        self.assertEqual((chrome.specular, chrome.reflection), (0.0, 0.75))
        self.assertEqual(fm.chrome_diffuse_scale({}, "chrome_rim"), 0.1)
        self.assertIsNone(fm.chrome_diffuse_scale({}, "rim"))
        self.assertEqual(fm.wheel_paint_scale("chrome_rim", {}), 0.1)

    def test_source_names(self):
        name = fm.with_source(fm.with_scale(trim_art.GLOSS_TECHNIQUE, 0.2), "plastic2")
        self.assertEqual(name, "dsf_trim_gloss@0.2~plastic2")
        self.assertEqual(fm.technique_scale(name), (trim_art.GLOSS_TECHNIQUE, 0.2))
        self.assertEqual(fm.technique_source(name), "plastic2")
        self.assertEqual(fm.technique_source("misc"), "misc")
        self.assertEqual(fm.classify(name), (fm.TEXTURED, fm.NODAMAGE))
        self.assertEqual(fm.technique_scale("dsf_trim_detail~misc"), ("dsf_trim_detail", 1.0))


class DsfGloss(unittest.TestCase):
    def test_mapping(self):
        satin = fm.Gloss(0.5, 5.0, 0.2, 1.0, 2.3)
        m = dm.gloss_material(satin, green=4)
        self.assertGreater(m.intensity, 0)
        self.assertAlmostEqual(m.power, 5.0, delta=5.0 * (2**0.25 - 1))  # on the power grid
        self.assertEqual(m.fresnel_power, dm.GLOSS_FRESNEL_POWER)
        self.assertAlmostEqual(m.bias, round(satin.f0, 3))
        # the reflection amount makes up for the dark texel green that masks it
        lighter = dm.gloss_material(satin, green=64)
        self.assertGreater(m.reflection, lighter.reflection)
        # no specular and no reflection: no gloss material
        self.assertIsNone(dm.gloss_material(fm.Gloss(0.0, 128.0, 0.0, 1.0), green=20))
        # chrome: no Fresnel term
        chrome = dm.gloss_material(fm.gloss_params({}, "chrome_rim"), green=120)
        self.assertEqual((chrome.fresnel_power, chrome.bias), dm.CHROME_FRESNEL)
        self.assertEqual(chrome.intensity, 0.0)
        # the Boss 429's plastic2 (SpecularAmount 12) is capped at the vanilla Lights intensity
        self.assertLessEqual(dm.gloss_material(fm.Gloss(12.0, 14.0, 0.0, 1.0), 20).intensity, dm.GLOSS_INTENSITY_MAX)

    def test_linear_green_reflection_denominator(self):
        # GPCH 155 (Lights_LOD1) and GPCH 130 (Lights) multiply g_hReflectionAmount by
        # D3D9 sRGB-decoded linear tex.g (dwCaps 0x409008 & 0x8000): issue #1020.
        import numpy as np

        chrome_default = fm.gloss_params({}, "chrome_rim")  # CubeScale 0.75 -> target 0.375
        c_default = round(float(dm._srgb_encode(np.array(0.10))) * 255)  # 89 (linear 0.10)
        m_default = dm.gloss_material(chrome_default, green=c_default, floor=dm.GLOSS_CELL_GREEN_FLOOR)
        eff_default = float(dm._srgb_decode(np.array(c_default / 255.0))) * m_default.reflection
        self.assertEqual(m_default.reflection, 4.0)
        self.assertAlmostEqual(eff_default, 0.375, delta=0.05)
        # VW_Beetle_66 override: ChromeDiffuseScale 0.03 (sRGB 49, linear 0.0307), CubeScale 0.77
        beetle = fm.gloss_params({"chrome_rim": {"CubeScale": 0.77, "ChromeDiffuseScale": 0.03}}, "chrome_rim")
        c_beetle = round(float(dm._srgb_encode(np.array(0.03))) * 255)  # 49
        m_beetle = dm.gloss_material(beetle, green=c_beetle, floor=dm.GLOSS_CELL_GREEN_FLOOR)
        self.assertEqual(m_beetle.reflection, 16.0)
        eff_beetle = float(dm._srgb_decode(np.array(c_beetle / 255.0))) * m_beetle.reflection
        self.assertGreater(eff_beetle, 0.35)

    def test_power_as_forza(self):
        # Forza's specular is Phong like DSF's, (R.L)^SpecularPower, so the power carries
        # over as is (#176): the Camaro ZL1 12's plastic2 (SpecularAmount 2.478, power
        # 23.55) was (R.V)^5.66, a lobe broad enough to light its splitter end to end.
        # With sRGB-linearised SpecularColor (0.4 -> 0.1329, #796), test power transfer
        # above GLOSS_MIN.
        zl1 = dm.gloss_material(
            fm.gloss_params({"plastic2": {"SpecularAmount": 4.0, "SpecularPower": 23.55}}, "plastic2"), 13
        )
        self.assertGreaterEqual(zl1.power, 23.55 / 2**0.25)
        self.assertLessEqual(zl1.power, 23.55 * 2**0.25)
        for power in (8.0, 20.0, 128.0):
            m = dm.gloss_material(fm.Gloss(1.0, power, 0.0, 1.0), 13)
            self.assertAlmostEqual(m.power, power, delta=power * (2**0.25 - 1))
        # broader than (R.V)^4 still not: a flat panel would light end to end
        self.assertEqual(dm.gloss_material(fm.Gloss(1.0, 1.5, 0.0, 1.0), 13).power, dm.GLOSS_POWER_RANGE[0])

    def test_specular_colour(self):
        from dsfforza.convert import decals

        def lin(c: float) -> float:
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

        # Forza linearises float4 SpecularColor from sRGB before multiplying SpecularAmount
        # (FH1 0x82c44740 -> 0x8244d220, FM4 0x8285cfd0 -> 0x82346b90; #796).
        self.assertAlmostEqual(fm.gloss_params({}, "plastic2").specular, 2.0 * lin(0.4))
        self.assertAlmostEqual(fm.gloss_params({}, "rubber_trim").specular, 1.0 * lin(0.5))
        self.assertAlmostEqual(fm.gloss_params({}, "rubber_trim").specular, 0.21404114, places=6)
        self.assertAlmostEqual(fm.gloss_params({}, "misc").specular, 0.2)
        # Edge values: exact parity with fm.srgb_to_linear on [0, 1.5], plus non-finite/negative/empty.
        for c in (0.0, 0.01, 0.04045, 0.05, 0.3, 0.4, 0.5, 0.78, 0.95, 1.0, 1.5):
            self.assertAlmostEqual(
                fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": c}}, "misc").specular,
                float(fm.srgb_to_linear(c)),
                places=12,
            )
        self.assertEqual(fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": 0.0}}, "misc").specular, 0.0)
        self.assertAlmostEqual(
            fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": 0.04}}, "misc").specular, 0.04 / 12.92
        )
        self.assertAlmostEqual(
            fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": 0.5}}, "misc").specular,
            0.21404114,
            places=6,
        )
        self.assertAlmostEqual(
            fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": 1.0}}, "misc").specular, 1.0
        )
        self.assertAlmostEqual(
            fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": 1.5}}, "misc").specular, lin(1.5)
        )
        for bad in (-0.5, float("nan"), float("inf"), float("-inf")):
            self.assertEqual(
                fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": bad}}, "misc").specular, 0.0
            )
        for empty in (None, ()):
            self.assertAlmostEqual(
                fm.gloss_params({"plastic2": {"SpecularAmount": 2.0, "SpecularColor": empty}}, "plastic2").specular,
                2.0 * lin(0.4),
            )
        # Rotor default (1.0, 0.95, 0.8) linearises per channel before Rec. 709 luminance.
        self.assertAlmostEqual(
            fm.gloss_params({}, "rotor").specular,
            2.0 * (0.2126 * lin(1.0) + 0.7152 * lin(0.95) + 0.0722 * lin(0.8)),
        )
        # Later achromatic <SpecularColor> clears earlier chromatic .r/.g/.b keys.
        override_xml = (
            '<ShaderSettings><misc><SpecularColor r="0.9" g="0.5" b="0.2" a="1"/>'
            '<SpecularColor r="0.5" g="0.5" b="0.5" a="1"/></misc></ShaderSettings>'
        )
        override_settings = fm.parse_shader_settings(override_xml)
        self.assertAlmostEqual(fm.gloss_params(override_settings, "misc").specular, 0.2 * lin(0.5))
        # A car's own achromatic colour (the Syclone's plastic2, 0.3 sRGB -> 0.0732 linear)
        settings = fm.parse_shader_settings(
            '<ShaderSettings><plastic2><SpecularPower value="3"/>'
            '<SpecularColor r="0.3" g="0.3" b="0.3" a="0"/></plastic2></ShaderSettings>'
        )
        self.assertAlmostEqual(settings["plastic2"]["SpecularColor"], 0.3)
        self.assertAlmostEqual(fm.gloss_params(settings, "dsf_trim_gloss~plastic2").specular, 2.0 * lin(0.3))
        # Coloured SpecularColor: per-channel sRGB->linear then Rec. 709 luminance
        # (e.g. MAZ_55_787B_91 gold rim_v2 (0.85, 0.71, 0.35), not srgb_to_linear(mean)).
        gold_xml = (
            '<ShaderSettings><rim_V2><SpecularAmount value="4"/>'
            '<SpecularColor r="0.85" g="0.71" b="0.35" a="1"/></rim_V2></ShaderSettings>'
        )
        gold_settings = fm.parse_shader_settings(gold_xml)
        expected_gold = 4.0 * (0.2126 * lin(0.85) + 0.7152 * lin(0.71) + 0.0722 * lin(0.35))
        self.assertAlmostEqual(fm.gloss_params(gold_settings, "rim_v2").specular, expected_gold)
        self.assertAlmostEqual(
            fm.gloss_params({"misc": {"SpecularAmount": 1.0, "SpecularColor": (1.0, 0.0, 0.0)}}, "misc").specular,
            0.2126,
        )
        # Empty-param default invariance for FH4 wheel_emblem (SpecularColor default = 1.0 -> 1.0).
        self.assertEqual(fm.gloss_params({}, "wheel_emblem").specular, 4.0)
        self.assertEqual(
            decals.spec("wheel_emblem", {}).gloss,
            (4.0 * dm.GLOSS_SPECULAR_SCALE, 128.0, ((1.65 - 1.0) / (1.65 + 1.0)) ** 2, 1.0),
        )
        # The Camaro ZL1 12's splitter (SpecularAmount 2.478, default plastic2 SpecularColor 0.4 sRGB):
        # linearised specular intensity 0.00329 falls below GLOSS_MIN (0.005).
        zl1 = {"plastic2": {"SpecularAmount": 2.478, "SpecularPower": 23.55}}
        self.assertIsNone(dm.gloss_material(fm.gloss_params(zl1, "plastic2"), 13))

    def test_merge(self):
        a = dm.GlossMaterial(0.5, 2.0, 0.0, 5.0, 0.06)
        b = dm.GlossMaterial(0.354, 2.0, 0.0, 5.0, 0.06)
        c = dm.GlossMaterial(0.0, 1.0, 4.0, 5.0, 0.06)
        merged = dm.merge_gloss({a: 10, b: 1, c: 5}, limit=2)
        self.assertEqual(merged, {a: a, b: a, c: c})
        self.assertEqual(dm.merge_gloss({a: 1, b: 1}, limit=8), {a: a, b: b})

    def test_exterior_keeps_twelve_most_used(self):
        mats = [dm.GlossMaterial(0.01, n, 1.0, 5.0, 0.06) for n in range(1, 14)]
        counts = {m: n for n, m in enumerate(mats, 1)}
        self.assertEqual(dm.Texturing(Path()).gloss_max, 12)
        self.assertEqual(dm.merge_gloss(counts), {mats[0]: mats[1], **{m: m for m in mats[1:]}})
        self.assertEqual(dm.merge_gloss(counts, None), {m: m for m in mats})

    def test_merge_closest_gloss_preserves_technique_totals(self):
        t = dm.Texturing(Path(), gloss_max=None)
        a, b, c = [dm.GlossMaterial(0.01, p, 1.0, 5.0, 0.06) for p in (4, 32, 33)]
        t.gloss_materials = [a, b, c]
        t.gloss = {10: 0, 11: 1, 12: 2, 13: 1}
        t.gloss_report = {"misc": {0: 1, 1: 2, 2: 6}, "frame": {1: 3}}
        t.merge_closest_gloss()
        self.assertEqual(t.gloss_materials, [a, c])
        self.assertEqual(t.gloss, {10: 0, 11: 1, 12: 1, 13: 1})
        self.assertEqual(t.gloss_report, {"misc": {0: 1, 1: 8}, "frame": {1: 3}})


def _marp(name: str, kind: int, value: bytes) -> Entry:
    data = name.encode().ljust(32, b"\0") + value.ljust(16, b"\0") + struct.pack("<I", kind) + b"\0" * 12
    return Entry("MARP", 0, len(data), 0, 0, None, payload=data)


def _maco(uid: bytes, path: str, params: dict[str, float], texture: bytes) -> Entry:
    marps = [_marp(k, 1, struct.pack("<f", v)) for k, v in params.items()]
    marps.append(_marp("g_texDiffuseMap", 9, texture))
    passes = [Entry("MARC", 0, 0, 0, 0, None, children=list(marps)) for _ in range(2)]
    passes.append(Entry("MARC", 0, 0, 0, 0, None, children=[_marp("g_shadowCastOffset", 1, struct.pack("<f", -5e-4))]))
    head = [
        Entry("MAHE", 0, 16, 0, 0, None, payload=uid + bytes(8)),
        Entry("MATX", 0, 0, 0, 0, None, payload=path.encode() + b"\0"),
    ]
    return Entry("MACO", 0, 0, 0, 0, None, children=head + passes)


LIGHTS = {  # the vanilla Lights material's
    "g_hSpecularIntensity": 1.0,
    "g_hSpecularPower": 150.0,
    "g_hReflectionAmount": 1.0,
    "g_hReflectionFresnelBias": -0.5,
    "g_hFresnelPower": 1.0,
}


class InstallGloss(unittest.TestCase):
    LIGHTS = LIGHTS

    def _drsp(self):
        tex = b"\x00\x12\x2b\x73\xd1\xfa\x12\x27"
        texc = Entry(
            "TEXC",
            0,
            0,
            0,
            0,
            None,
            children=[
                Entry("UIDC", 0, 8, 0, 0, None, payload=tex),
                Entry("DXTC", 0, 0, 0, 0, None, payload=b"DDS "),
            ],
        )
        chassis = _maco(b"C" * 8, r"R:\x\Car_Chassis.matxml", {"g_hSpecularIntensity": 0.03}, tex)
        lights = _maco(b"L" * 8, r"R:\x\Car_Lights.matxml", self.LIGHTS, tex)
        sbmc = Entry("SBMC", 0, 0, 0, 0, None, children=[])
        return Entry("DRSP", 0, 0, 0, 0, None, children=[texc, chassis, lights, sbmc])

    def test_install_full(self):
        drsp = self._drsp()
        gloss = [dm.GlossMaterial(0.125, 1.41, 2.0, 5.0, 0.155), dm.GlossMaterial(0.0, 1.0, 2.83, 16.0, 1.0)]
        installed = dm.install_full(None, drsp, b"DDS2", gloss=gloss, gloss_prefix=b"\x01\x02\x03\x84")
        self.assertEqual([e.tag for e in drsp.children], ["TEXC", "MACO", "MACO", "MACO", "MACO", "SBMC"])
        self.assertEqual(installed.materials[dm.CHASSIS], b"C" * 8)
        for n, mat in enumerate(gloss):
            uid = installed.materials[f"{dm.GLOSS_PREFIX}{n}"]
            self.assertEqual(uid, dm.gloss_uid(b"\x01\x02\x03\x84", n))
            self.assertEqual((uid[1], uid[7], uid[6] & 0x80), (0x12, 0x2D, 0))  # vanilla-looking, top bit clear
            self.assertEqual(installed.layout[uid], (32, 5))  # the Lights material's layout
            maco = drsp.children[3 + n]
            self.assertEqual(dm.material_info(None, maco)["uid"], uid)
            params = dm.material_params(None, maco)
            for name, value in mat.params().items():
                self.assertAlmostEqual(params[name], value, places=5)
        # the host's own materials are untouched
        host = dm.material_params(None, drsp.children[2])
        self.assertEqual({k: host[k] for k in self.LIGHTS}, self.LIGHTS)
        # nothing to add: no new MACO
        drsp = self._drsp()
        dm.install_full(None, drsp, b"DDS2")
        self.assertEqual(len(drsp.children), 4)


class _Vertex:
    def __init__(self, position, uv0):
        self.position, self.uv0, self.uv1, self.normal = position, uv0, (0.0, 0.0), (1.0, 0.0, 0.0)
        self.extra = bytes((90, 0, 0, 0))


class _Sub:
    def __init__(self, material, tris, uv_transform=(0.0, 1.0, 0.0, 1.0), lod=1):
        self.material, self.lod, self.uv_transform, self._tris = material, lod, uv_transform, tris

    def triangles(self):
        return self._tris


class _Section:
    def __init__(self, name, vertices, subsections):
        self.name, self.vertices, self.subsections = name, vertices, subsections

    def vertices_for(self, _sub):
        return self.vertices


class TexturingGloss(unittest.TestCase):
    """Flat black trims with Forza's specular (trim_art.GLOSS_TECHNIQUE cells) and rims take
    gloss kinds. Cockpit classifiers also require an explicit gloss filter."""

    def setUp(self):
        size = 32
        nodamage = bytearray()
        for _ in range(size * size):
            nodamage += bytes((6, 6, 6, 255))  # opaque near black (the Cougar's scoop: 2 to 7)
        wheel = bytearray()
        for _ in range(size * size):
            wheel += bytes((180, 180, 180, 255))  # a silver rim
        atlases = {
            fm.NODAMAGE: (size, size, nodamage),
            fm.LIGHTS: (size, size, bytearray(size * size * 4)),
            fm.WHEEL: (size, size, wheel),
        }

        class FakeAtlases:
            def __init__(self, *_a, **_k):
                self.car_dir = None

            def get(self, family):
                return atlases[family]

        self.patches = [
            mock.patch.object(fm, "AtlasCache", FakeAtlases),
            mock.patch.object(dm.Texturing, "wheel_texture", lambda _self: True),
            mock.patch.object(fm, "shader_settings", lambda _car_dir: {"plastic2": {"SpecularAmount": 4.0}}),
        ]
        for p in self.patches:
            p.start()
        corners = [
            _Vertex((-0.1, 0.0, 0.0), (0.1, 0.1)),
            _Vertex((-0.1, 0.2, 0.0), (0.9, 0.1)),
            _Vertex((-0.1, 0.2, 0.2), (0.9, 0.9)),
        ]
        self.trim = _Sub(fm.with_source(trim_art.GLOSS_TECHNIQUE, "plastic2"), [(0, 1, 2)])
        self.flat = _Sub(fm.with_source(trim_art.GLOSS_TECHNIQUE, "frame"), [(0, 1, 2)])
        self.badge = _Sub("emblem", [(0, 1, 2)])
        self.body = _Section("body", corners, [self.trim, self.flat])
        self.rim = _Sub("rim", [(0, 1, 2)])
        self.chrome = _Sub("chrome_rim", [(0, 1, 2)], uv_transform=(0.0, 0.5, 0.0, 0.5))
        self.wheel = _Section("wheel", corners, [self.rim, self.chrome])

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_kinds(self):
        t = dm.Texturing(Path(), size=(64, 64))
        t.plan([self.body], {1}, wheels=([self.wheel], {1}))
        kinds = {sub.material: t.material(sec, sub) for sec, sub in ((self.body, self.trim), (self.body, self.flat))}
        self.assertTrue(kinds[self.trim.material].startswith(dm.GLOSS_PREFIX))
        self.assertEqual(kinds[self.flat.material], dm.CHASSIS)  # frame: no specular, no reflection in Forza
        rim, chrome = t.material(self.wheel, self.rim), t.material(self.wheel, self.chrome)
        self.assertTrue(rim.startswith(dm.GLOSS_PREFIX) and chrome.startswith(dm.GLOSS_PREFIX))
        self.assertNotEqual(rim, chrome)
        self.assertEqual(len(t.gloss_materials), 3)
        self.assertTrue(dm.is_atlas_kind(rim))
        # atlas UVs, as for the Chassis material
        _uvs, key = t.triangle_uvs(self.wheel, self.rim, 0, [v.uv0 for v in self.wheel.vertices])
        self.assertEqual(key[0], fm.WHEEL)
        _uvs, key = t.triangle_uvs(self.body, self.trim, 0, [v.uv0 for v in self.body.vertices])
        self.assertEqual(key[:4], ("swatch", 6, 6, 6))
        # the binding maps the kinds to the entry's gloss materials
        installed = dm.Installed(
            {dm.CHASSIS: b"C" * 8, dm.LIGHTS_MAT: b"L" * 8, rim: b"R" * 8, chrome: b"H" * 8}, b"T" * 8, {}
        )
        binding = dm.Binding(t, installed)
        self.assertEqual(forza2dsf.wheel_material(binding, self.wheel, self.rim, forza2dsf.SHARED), b"R" * 8)

    def test_disabled(self):
        t = dm.Texturing(Path(), size=(64, 64), gloss_enabled=False)
        t.plan([self.body], {1}, wheels=([self.wheel], {1}))
        self.assertEqual(t.material(self.wheel, self.rim), dm.CHASSIS)
        self.assertEqual(t.gloss_materials, [])

    def test_chrome_rim_procedural_swatch_and_wheel_albedo(self):
        # Confirmed-static (FH1 0xe9ae8, FM4 0x44d48): chrome_rim has no baseSampler fetch;
        # it resolves to a procedural solid swatch of linear ChromeDiffuseScale even when
        # wheel.xds has black (0) texels or tiling UVs, without overwriting rim texels.
        import numpy as np

        t = dm.Texturing(Path(), size=(64, 64))
        # Put black (0, 0, 0) in the chrome_rim UV quadrant and tiling UVs on a second chrome sub.
        px = np.frombuffer(fm.AtlasCache(Path()).get(fm.WHEEL)[2], dtype=np.uint8).reshape(32, 32, 4)
        px[:16, :16, :3] = 0
        tiling_chrome = _Sub("chrome_rim", [(0, 1, 2)], uv_transform=(2.0, 1.0, 0.0, 1.0))
        wheel = _Section("wheel", self.wheel.vertices, [self.rim, self.chrome, tiling_chrome])
        t.plan([self.body], {1}, wheels=([wheel], {1}))
        for sub in (self.chrome, tiling_chrome):
            sm = t.submaterial(wheel, sub)
            self.assertEqual(sm.kind, "swatch")
            self.assertEqual(sm.colour, (89, 89, 89, 255))
            kind = t.material(wheel, sub)
            self.assertTrue(kind.startswith(dm.GLOSS_PREFIX))
            gm = t.gloss_materials[int(kind[len(dm.GLOSS_PREFIX) :])]
            self.assertEqual(gm.reflection, 4.0)
            self.assertEqual((gm.fresnel_power, gm.bias), dm.CHROME_FRESNEL)
            # wheel_albedo and wheel_gloss both reflect the procedural chrome swatch
            albedo = t.wheel_albedo(wheel, sub)(0, np.array([[1.0, 0.0, 0.0]]))
            self.assertAlmostEqual(float(albedo[0, 1]), 0.10, places=2)
            _si, _se, rmu, _ramt = t.wheel_gloss(wheel, sub)(0, np.array([[1.0, 0.0, 0.0]]))
            self.assertAlmostEqual(float(rmu[0].min()), 0.40, places=2)
            self.assertGreater(float(rmu[0].mean()), 0.40)
        # Rim texels in the unblacked quadrant got linear * 0.65 (180 -> 148), not chrome's 0.1
        self.assertEqual(int(px[24, 24, 1]), 148)


class TrimArtGloss(unittest.TestCase):
    """Visible flat black trims whose technique has a specular go to GLOSS cells, swatch
    subsections too; techniques without one stay on the shared trim."""

    def test_split(self):
        import numpy as np

        size = 16
        px = np.zeros((size, size, 4), np.uint8)
        px[..., :3] = 24  # the shared trim's colour
        px[..., 3] = 255
        atlas = (size, size, bytearray(px.tobytes()))

        class FakeAtlases:
            car_dir = None

            def get(self, _family):
                return atlas

        verts = []

        def quad(y, x0, x1, uv):
            base = len(verts)
            for p in [(x0, y, 0.1), (x1, y, 0.1), (x1, y, -0.1), (x0, y, -0.1)]:
                verts.append(carbin.Vertex(p, uv, (0.5, 0.5), (0.0, 1.0, 0.0), bytes((100, 0, 0, 0))))
            return [base, base + 1, base + 2, base, base + 2, base + 3]

        textured = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        swatch = (0.5, 0.0, 0.5, 0.0, 0.0, 1.0, 0.0, 1.0)  # every vertex samples (0.5, 0.5)
        misc = carbin.SubSection("misc", 1, 4, textured, quad(0.0, -0.3, -0.1, (0.1, 0.1)) + [])
        # textured UVs: spread the quad's UVs over the atlas
        for i, uv in zip(misc.indices[:4], ((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9))):
            verts[i] = carbin.Vertex(verts[i].position, uv, verts[i].uv1, verts[i].normal, verts[i].extra)
        plastic2 = carbin.SubSection("plastic2", 1, 4, swatch, quad(0.0, 0.1, 0.3, (0.0, 0.0)))
        frame = carbin.SubSection("frame", 1, 4, swatch, quad(0.0, 0.35, 0.45, (0.0, 0.0)))
        section = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [misc, plastic2, frame])
        # PaintScale 1: drawn at the shared trim's colour (Normal.xml's 0.25 and 0.75 would draw them darker).
        # SpecularAmount 4.0 on plastic2 keeps linearised specular (4 * 0.1329 * 0.01 = 0.00531) above GLOSS_MIN.
        settings = {"misc": {"PaintScale": 1.0}, "plastic2": {"PaintScale": 1.0, "SpecularAmount": 4.0}}
        (out,), report = trim_art.split_trim_art([section], FakeAtlases(), settings=settings)
        names = [s.material for s in out.subsections]
        self.assertEqual(
            names,
            [
                fm.with_source(trim_art.GLOSS_TECHNIQUE, "misc"),
                fm.with_source(trim_art.GLOSS_TECHNIQUE, "plastic2"),
                "frame",
            ],
        )
        self.assertEqual(report["body/misc"]["gloss"], 2)
        self.assertEqual(report["body/plastic2"]["gloss"], 2)
        self.assertNotIn("body/frame", report)
        # the swatch keeps its UV transform: Texturing samples its one texel
        self.assertEqual(out.subsections[1].uv_transform, swatch)


class CockpitGloss(unittest.TestCase):
    """The outside parts the interior entry draws (the cockpit carbin's bonnet, A-pillars and
    mirrors, the shell) take gloss materials and the shared chrome, as the exterior does; the
    cabin doesn't (#232)."""

    def test_binding(self):
        from dsfforza.convert import cockpit

        corners = [
            _Vertex((0.0, 0.0, 0.0), (0.1, 0.1)),
            _Vertex((0.1, 0.0, 0.0), (0.9, 0.1)),
            _Vertex((0.1, 0.1, 0.0), (0.9, 0.9)),
        ]
        misc, chrome, black = _Sub("misc", [(0, 1, 2)]), _Sub("chrome_2", [(0, 1, 2)]), _Sub("black", [(0, 1, 2)])
        hood = _Section("hooda", corners, [misc, chrome, black])
        cabin_misc, cabin_chrome = _Sub("misc", [(0, 1, 2)]), _Sub("chrome", [(0, 1, 2)])
        cabin = _Section("interior", corners, [cabin_misc, cabin_chrome])
        shell_chrome = _Sub("chrome", [(0, 1, 2)], lod=5)
        shell = _Section("doorL", corners, [shell_chrome])

        class FakeTexturing:
            def material(self, section, sub):
                return "gloss0" if sub is misc else (fm.TRIM if section is shell else dm.CHASSIS)

            def triangle_uvs(self, _section, _sub, _k, raw_uvs):
                return raw_uvs, None

            def solid_uv(self, _key):
                return (0.25, 0.25)

        mats = cockpit.InteriorMaterials(b"I" * 8, None, b"T" * 8, {}, {}, None, 0)
        shared = {"paint": b"P" * 8, "glass": b"G" * 8, "trim": b"R" * 8, "chrome": forza2dsf.CHROME}
        outside = {id(hood), id(shell)}.__contains__
        binding = cockpit.CockpitBinding(
            FakeTexturing(), mats, (0.5, 0.5), {"gloss0": b"g" * 8}, lambda s: outside(id(s))
        )
        self.assertEqual(binding.material(hood, misc, shared), b"g" * 8)
        self.assertEqual(binding.material(hood, chrome, shared), forza2dsf.CHROME)
        self.assertEqual(binding.material(hood, black, shared), b"I" * 8)  # no gloss: the atlas
        self.assertEqual(binding.material(shell, shell_chrome, shared), forza2dsf.CHROME)
        # The shell's chrome isn't drawn as a flat trim cell (add_geometry puts it on CHROME_UV).
        _uvs, key = binding.triangle_uvs(shell, shell_chrome, 0, [v.uv0 for v in corners])
        self.assertIsNone(key)
        # The cabin keeps its atlas: Forza draws it with the cockpit_ variants on interior_LOD0.
        self.assertEqual(binding.material(cabin, cabin_misc, shared), b"I" * 8)
        self.assertEqual(binding.material(cabin, cabin_chrome, shared), b"I" * 8)

    def test_gloss_filter(self):
        size = 32
        nodamage = bytearray(bytes((6, 6, 6, 255)) * size * size)
        atlases = {fm.NODAMAGE: (size, size, nodamage), fm.LIGHTS: (size, size, bytearray(size * size * 4))}

        class FakeAtlases:
            def __init__(self, *_a, **_k):
                pass

            def get(self, family):
                return atlases[family]

        corners = [
            _Vertex((0.0, 0.0, 0.0), (0.1, 0.1)),
            _Vertex((0.1, 0.0, 0.0), (0.9, 0.1)),
            _Vertex((0.1, 0.1, 0.0), (0.9, 0.9)),
        ]
        outside = _Sub("misc", [(0, 1, 2)], lod=0)
        inside = _Sub("misc", [(0, 1, 2)], lod=0)
        hood, cabin = _Section("hooda", corners, [outside]), _Section("dash", corners, [inside])

        def classifier(_name):
            return fm.TEXTURED, fm.NODAMAGE

        def on_hood(section, _sub):
            return section is hood

        with mock.patch.object(fm, "AtlasCache", FakeAtlases), mock.patch.object(fm, "shader_settings", lambda _d: {}):
            t = dm.Texturing(Path(), size=(64, 64), classifier=classifier, gloss_filter=on_hood)
            t.plan([hood, cabin], {0})
            self.assertTrue(t.material(hood, outside).startswith(dm.GLOSS_PREFIX))
            self.assertEqual(t.material(cabin, inside), dm.CHASSIS)
            gloss = t.gloss_materials[0]
            # The cockpit lifts its trims (CockpitOptions.trim_lift): the reflection is
            # scaled by the green as drawn, so a lifted trim reflects less.
            t = dm.Texturing(Path(), size=(64, 64), classifier=classifier, gloss_filter=on_hood, lift={fm.NODAMAGE: 40})
            t.plan([hood], {0})
            self.assertLess(t.gloss_materials[0].reflection, gloss.reflection)
            # Without a filter a classifier's Texturing (the cockpit) plans none.
            t = dm.Texturing(Path(), size=(64, 64), classifier=classifier)
            t.plan([hood], {0})
            self.assertEqual(t.material(hood, outside), dm.CHASSIS)


if __name__ == "__main__":
    unittest.main()
