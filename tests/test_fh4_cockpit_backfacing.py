"""FH4 cockpit backfacingGeo MATI-parent recovery. No media or Blender required."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import fh4, fh4_glass


def _ns():
    keys = SimpleNamespace(
        DiffuseColorAColorParam=0xEF5CCE09,
        ColorColorParam=0x57C321A6,
        ColorGroupColorParam=0x73A9E2DF,
        DiffuseColorGroupColorParam=0xF51639BE,
        DiffuseColorColorParam=0x63040D89,
        UniqueBaseColorColorParam=0xEA718FBE,
        PaintColorGroupColorParam=0x0014A502,
        PaintColorColorParam=0xC0CB2820,
    )
    return {"ShaderParameterName": keys}


def _mat(name, shader, parent, *, colour=None, param_key=0xEF5CCE09, primary_paint=False):
    params = {}
    if colour is not None:
        params[param_key] = SimpleNamespace(type=1, value=(*colour, 1.0))
    return SimpleNamespace(
        name=name,
        parent_material=parent,
        primary_paint=primary_paint,
        params=SimpleNamespace(shader_name=shader, parameters=params),
    )


def _mesh(name="mirrorBaseL_a_LODS0", *, render_pass=0x11, mask=2, bone_index=0):
    return SimpleNamespace(
        name=name,
        render_pass=render_pass,
        levels_of_detail=mask,
        material_id=0,
        bone_index=bone_index,
        skinning_elements_count=0,
    )


class CockpitBackfacingRole(unittest.TestCase):
    def setUp(self):
        self.sheets = SimpleNamespace(ns=_ns())

    def test_backing_parents_and_shaders_stay_rejected(self):
        mesh = _mesh()
        for parent, shader in (
            (r"Game:\Media\cars\_library\materials\specificuse\backfacinggeo.materialbin", "simplediffuse"),
            (r"Game:\Media\cars\_library\materials\interior_donotuse\backfacinggeo.materialbin", "zeroblack"),
            (r"Game:\Media\cars\_library\materials\specificuse\zeroblack.materialbin", "simplediffuse"),
            (r"Game:\Media\cars\_library\materials\specificuse\frame.materialbin", "simplediffuse"),
            # Independent check: backing parent stem alone with a real non-backing shader.
            (
                r"Game:\Media\cars\_library\materials\specificuse\backfacinggeo.materialbin",
                "ch2diffnormglossalphaemissive",
            ),
            (r"Game:\Media\cars\_library\materials\specificuse\frame.materialbin", "int_simplediffuse"),
            # Independent check: backing shader alone (including mixed case) with a real parent.
            (r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin", "simplediffuse"),
            (r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin", "SimpleDiffuse"),
            (r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin", "ZeroBlack"),
        ):
            mat = _mat("backfacingGeo", shader, parent, colour=(0.0, 0.0, 0.0), param_key=0x57C321A6)
            self.assertIsNone(fh4.cockpit_backfacing_role("Doors", "mirrorbasel", mesh, mat, sheets=self.sheets))

    def test_non_opaque_passes_stay_rejected(self):
        parent = r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin"
        mat = _mat("backfacingGeo", "ch2diffnormglossalphaemissive", parent, colour=(0.0015, 0.0015, 0.0015))
        for rp in (0x1C, 0x38, 0x3C):
            self.assertIsNone(
                fh4.cockpit_backfacing_role("Doors", "mirrorbasel", _mesh(render_pass=rp), mat, sheets=self.sheets)
            )

    def test_real_mati_parents_resolve_by_actual_material(self):
        mesh = _mesh()
        plastic = _mat(
            "backfacinggeo|mirrorbasel_a",
            "ch2diffnormglossalphaemissive",
            r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin",
            colour=(0.0015, 0.0015, 0.0015),
        )
        self.assertEqual(
            fh4.cockpit_backfacing_role("Doors", "mirrorbasel", mesh, plastic, sheets=self.sheets),
            "dsf_trim_art",
        )

        blackglass = _mat(
            "backfacinggeo",
            "int_simplediffuse",
            r"Game:\Media\cars\_library\materials\specificuse\blackglass.materialbin",
            colour=(0.0048, 0.0048, 0.0048),
            param_key=0x57C321A6,
        )
        self.assertEqual(
            fh4.cockpit_backfacing_role("InteriorWindows", "glasslfint", mesh, blackglass, sheets=self.sheets),
            "black_glass",
        )

        dash_plastic = _mat(
            "backfacinggeo",
            "int_ch2_simplenormalao_glossvar_001",
            r"Game:\Media\cars\_library\materials\interior_plastic\plastic_textured_001.materialbin",
            colour=(0.09, 0.09, 0.09),
            param_key=0x57C321A6,
        )
        self.assertEqual(
            fh4.cockpit_backfacing_role("Dash", "dashstructure", mesh, dash_plastic, sheets=self.sheets),
            "interior",
        )

        chrome = _mat(
            "backfacinggeo",
            "ext_simplemetal",
            r"Game:\Media\cars\_library\materials\exterior_metal\chrome.materialbin",
            colour=None,
        )
        self.assertEqual(
            fh4.cockpit_backfacing_role("Doors", "doorhandlelf", mesh, chrome, sheets=self.sheets),
            "chrome",
        )

        fixed_paint = _mat(
            "backfacinggeo",
            "carpaint_standard",
            r"Game:\Media\cars\_library\materials\exterior_misc\carpaint.materialbin",
            colour=(0.26, 0.025, 0.004),
            param_key=0xC0CB2820,
            primary_paint=False,
        )
        self.assertEqual(
            fh4.cockpit_backfacing_role("Doors", "mirrorbasel", mesh, fixed_paint, sheets=self.sheets),
            "dsf_trim_art",
        )

    def test_unresolved_non_chrome_metal_stays_rejected(self):
        mesh = _mesh("engine_a_LOD0")
        anodized = _mat(
            "backfacinggeo",
            "m_ch2normglossalphaemissive",
            r"Game:\Media\cars\_library\materials\exterior_metal\metal_anodized.materialbin",
            colour=None,
        )
        self.assertIsNone(fh4.cockpit_backfacing_role("Engine", "engine", mesh, anodized, sheets=self.sheets))

    def test_chrome_bypass_requires_exterior_cockpit_section(self):
        mesh = _mesh("trim_a_LODS0")
        unresolved_chrome = _mat(
            "backfacinggeo",
            "ext_simplemetal",
            r"Game:\Media\cars\_library\materials\wetinterior\metal\chrome.materialbin",
            colour=None,
        )
        # Exterior cockpit sections route "chrome" to GLOBAL_LOD_Chrome.
        self.assertEqual(
            fh4.cockpit_backfacing_role("Doors", "doorhandlelf", mesh, unresolved_chrome, sheets=self.sheets),
            "chrome",
        )
        # Cabin sections do not route "chrome" to GLOBAL_LOD_Chrome and would otherwise draw white.
        for kind, part in (
            ("Dash", "dash"),
            ("Dash", "steering"),
            ("Seats", "seatl"),
            ("Doors", "doorcardlf"),
            ("CenterConsole", "console"),
        ):
            self.assertIsNone(fh4.cockpit_backfacing_role(kind, part, mesh, unresolved_chrome, sheets=self.sheets))
        # A cabin chrome draw with an explicit diffuse swatch falls back to shaded interior trim.
        tinted_chrome = _mat(
            "backfacinggeo",
            "w_int_simplediffuse",
            r"Game:\Media\cars\_library\materials\wetinterior\metal\chrome.materialbin",
            colour=(0.0048, 0.0048, 0.0048),
            param_key=0x57C321A6,
        )
        self.assertEqual(
            fh4.cockpit_backfacing_role("Dash", "dash", mesh, tinted_chrome, sheets=self.sheets),
            "interior",
        )

    def test_deferred_chrome_skips_swatch_allocation_and_unresolved_log(self):
        mesh = _mesh("doorHandleLF_a_LODS0")
        chrome_mat = _mat(
            "backfacinggeo",
            "ext_simplemetal",
            r"Game:\Media\cars\_library\materials\exterior_metal\chrome.materialbin",
            colour=None,
        )
        sheets = fh4.Sheets(_ns())
        decoded = (
            np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]),
            np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0], [0.0, 0.0, 1.0]]),
            0,
            np.array([0, 1, 2], dtype=np.int64),
        )
        _, vertices, indices, heater = fh4.mesh_data(
            None, mesh, chrome_mat, "doorhandlelf", 0, sheets, chrome=True, decoded=decoded
        )
        self.assertFalse(heater)
        self.assertEqual(len(indices), 3)
        self.assertEqual([v.uv0 for v in vertices], [(0.5, 0.5)] * 3)
        self.assertEqual(sheets.cells, {})
        self.assertEqual(sheets.unresolved, set())

    def test_missing_parent_or_non_backfacing_slot_returns_none(self):
        mesh = _mesh()
        no_parent = _mat("backfacingGeo", "ch2diffnormglossalphaemissive", None, colour=(0.0015, 0.0015, 0.0015))
        self.assertIsNone(fh4.cockpit_backfacing_role("Doors", "mirrorbasel", mesh, no_parent, sheets=self.sheets))
        other_slot = _mat(
            "gls_clear",
            "int_simplediffuse",
            r"Game:\Media\cars\_library\materials\specificuse\blackglass.materialbin",
            colour=(0.0048, 0.0048, 0.0048),
            param_key=0x57C321A6,
        )
        self.assertIsNone(fh4.cockpit_backfacing_role("Doors", "mirrorbasel", mesh, other_slot, sheets=self.sheets))

    def test_read_parts_recovers_cockpit_only_and_keeps_exterior_untouched(self):
        rig = SimpleNamespace(bones=[SimpleNamespace(name="boneDoorLF", transform=np.eye(4))])
        mirror_mesh = _mesh("mirrorBaseL_a_LODS0", render_pass=0x11, mask=2)
        mirror_mat = _mat(
            "backfacingGeo",
            "ch2diffnormglossalphaemissive",
            r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin",
            colour=(0.0015, 0.0015, 0.0015),
        )
        backing_mesh = _mesh("wingMirrorL_a_LODS0", render_pass=0x11, mask=2)
        backing_mesh.material_id = 1
        backing_mat = _mat(
            "backfacingGeo",
            "simplediffuse",
            r"Game:\Media\cars\_library\materials\specificuse\backfacinggeo.materialbin",
            colour=(0.0, 0.0, 0.0),
            param_key=0x57C321A6,
        )
        door_model = SimpleNamespace(
            attachment=(0, "doors.modelbin"),
            draw_groups=fh4.EXTERIOR | fh4.COCKPIT,
            meshes=[mirror_mesh, backing_mesh],
            materials=[mirror_mat, backing_mat],
            skeleton=rig,
        )
        win_mesh = _mesh("glassLFInt_a_LODS0", render_pass=0x11, mask=2)
        win_mat = _mat(
            "backfacinggeo",
            "int_simplediffuse",
            r"Game:\Media\cars\_library\materials\specificuse\blackglass.materialbin",
            colour=(0.0048, 0.0048, 0.0048),
            param_key=0x57C321A6,
        )
        win_model = SimpleNamespace(
            attachment=(1, "interiorwindows.modelbin"),
            draw_groups=fh4.COCKPIT,
            meshes=[win_mesh],
            materials=[win_mat],
            skeleton=rig,
        )

        parts = [("Doors", door_model, 2, 0, False), ("InteriorWindows", win_model, 2, 0, False)]
        scene = SimpleNamespace(part_wheels=SimpleNamespace(models=[]))
        sheets = Mock(ns=_ns(), private_gauge=None)
        triangle = (np.zeros((3, 3)), [None] * 3, np.arange(3), False)
        sections, cabin = {}, {}
        bindings = {"boneDoorLF": tuple(map(tuple, np.eye(4)))}
        with (
            patch.object(fh4.parts, "models", return_value=parts),
            patch.object(fh4.parts, "mesh_data", return_value=triangle),
            patch.object(fh4.parts, "_window_panels", return_value=({}, set(), bindings)),
        ):
            fh4.read_parts(
                None,
                scene,
                (0, 1),
                None,
                sheets,
                sections,
                cabin,
                {},
                has_clips=False,
                hidden=(),
                inputs={},
                door_bones=set(),
            )
        # Exterior sections remain completely empty (untouched).
        self.assertEqual(sections, {})
        # Cockpit recovers mirrorBaseL (plastic_RGH -> body/dsf_trim_art with DoorSection)
        # and glassLFInt (blackglass -> window_trim/black_glass), while wingMirrorL
        # (specificuse/backfacinggeo) stays excluded.
        self.assertEqual(set(cabin), {"body", "window_trim"})
        self.assertEqual([s.material for s in cabin["body"].subsections], ["dsf_trim_art"])
        self.assertIsInstance(cabin["body"].subsections[0], fh4_glass.DoorSection)
        self.assertEqual(cabin["body"].subsections[0].origin.bone, "boneDoorLF")
        self.assertEqual([s.material for s in cabin["window_trim"].subsections], ["black_glass"])
        self.assertIsInstance(cabin["window_trim"].subsections[0], fh4_glass.DoorSection)

    def test_deferred_cockpit_emits_after_exterior_swatch_allocation(self):
        rig = SimpleNamespace(bones=[SimpleNamespace(name="root", transform=np.eye(4))])
        win_mesh = _mesh("glassLFInt_a_LODS0", render_pass=0x11, mask=2)
        win_mat = _mat(
            "backfacinggeo",
            "int_simplediffuse",
            r"Game:\Media\cars\_library\materials\specificuse\blackglass.materialbin",
            colour=(0.0048, 0.0048, 0.0048),
            param_key=0x57C321A6,
        )
        win_model = SimpleNamespace(
            attachment=(0, "interiorwindows.modelbin"),
            draw_groups=fh4.COCKPIT,
            meshes=[win_mesh],
            materials=[win_mat],
            skeleton=rig,
        )
        ext_mesh = _mesh("body_a_LOD0", render_pass=0x11, mask=2)
        ext_mat = _mat(
            "plastic_RGH",
            "ch2diffnormglossalphaemissive",
            r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin",
            colour=(0.02, 0.02, 0.02),
        )
        ext_model = SimpleNamespace(
            attachment=(1, "body.modelbin"),
            draw_groups=fh4.EXTERIOR,
            meshes=[ext_mesh],
            materials=[ext_mat],
            skeleton=rig,
        )

        # InteriorWindows precedes Body in the attachment list (as on AST_One77_10).
        parts = [("InteriorWindows", win_model, 2, 0, False), ("Body", ext_model, 2, 0, False)]
        scene = SimpleNamespace(part_wheels=SimpleNamespace(models=[]))
        sheets = Mock(ns=_ns(), private_gauge=None)
        order = []
        triangle = (np.zeros((3, 3)), [None] * 3, np.arange(3), False)

        def record_mesh_data(_model, mesh, *_args, **_kwargs):
            order.append(mesh.name)
            return triangle

        sections, cabin = {}, {}
        with (
            patch.object(fh4.parts, "models", return_value=parts),
            patch.object(fh4.parts, "mesh_data", side_effect=record_mesh_data),
            patch.object(fh4.parts, "_window_panels", return_value=({}, set(), {})),
        ):
            fh4.read_parts(
                None,
                scene,
                (0, 1),
                None,
                sheets,
                sections,
                cabin,
                {},
                has_clips=False,
                hidden=(),
                inputs={},
                door_bones=set(),
            )
        # Exterior draw allocates its swatch before the deferred cockpit backfacingGeo draw.
        self.assertEqual(order, ["body_a_LOD0", "glassLFInt_a_LODS0"])
        self.assertIn("body", sections)
        self.assertIn("window_trim", cabin)

    def test_parent_material_reads_mati_and_restores_stream_position(self):
        class FakeStream:
            def __init__(self, path):
                self.pos = 12
                self.path = path

            def tell(self):
                return self.pos

            def seek(self, p):
                self.pos = p

            def read_7bit_string(self):
                self.pos += len(self.path)
                return self.path

        path = r"Game:\Media\cars\_library\Materials\exterior_plastic\plastic_RGH.materialbin"
        stream = FakeStream(path)

        class FakeBundle:
            def deserialize(self, s):
                s.pos = 99
                self.blobs = {1: [SimpleNamespace(stream=FakeStream(path))], 2: []}

        ns = {"Bundle": FakeBundle, "Tag": SimpleNamespace(MATI=1, MATL=2)}
        self.assertEqual(fh4._parent_material(ns, stream), path)
        self.assertEqual(stream.pos, 12)


if __name__ == "__main__":
    unittest.main()
