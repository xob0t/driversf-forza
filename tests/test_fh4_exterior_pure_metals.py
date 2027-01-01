"""Tests for exterior FH4 neutral bare-metal routing to shared chrome."""

from __future__ import annotations

import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import fh4_forzavista as vista
from dsfforza.convert.fh4 import materials, parts
from dsfforza.convert.fh4.sheets import Sheets


def _param(value=None, *, path=None):
    return SimpleNamespace(value=value, path=path)


def _mat(
    shader: str,
    params: dict[int, object],
    *,
    name: str = "ID10_metal_smooth",
    primary_paint: bool = False,
    mfr_solid_override: bool = False,
):
    wrapped = {k: (v if hasattr(v, "value") or hasattr(v, "path") else _param(v)) for k, v in params.items()}
    return SimpleNamespace(
        name=name,
        params=SimpleNamespace(shader_name=shader, parameters=wrapped),
        primary_paint=primary_paint,
        mfr_solid_override=mfr_solid_override,
    )


def _mesh(name: str = "trunkCustom_a_LOD0", *, render_pass: int = 0x11, lods: int = 0x02):
    return SimpleNamespace(
        name=name,
        render_pass=render_pass,
        levels_of_detail=lods,
        material_id=0,
        bone_index=0,
        skinning_elements_count=0,
        morph_weights_count=0,
    )


def _alu_m_ch2(name: str = "ID10_metal_smooth"):
    return _mat(
        "m_ch2normglossalphaemissive",
        {
            em.COLOUR: (1.0, 1.0, 1.0, 1.0),
            em.MULTIPLIER: (0.9132, 0.9215, 0.9245, 1.0),
            em.CH2_DIFFUSE: False,
            em.CH2_LERP: False,
            em.EMISSION: False,
        },
        name=name,
    )


def _alu_m_ch1_rp38(name: str = "ID24_blackGlass"):
    return _mat(
        "m_ch1normglossalphaemissive",
        {
            em.COLOUR: (1.0, 1.0, 1.0, 1.0),
            em.MULTIPLIER: (0.9132, 0.9215, 0.9245, 1.0),
            em.DIFFUSE_MAP: False,
            em.LERP: False,
            em.EMISSION: False,
            em.USE_OPACITY: True,
        },
        name=name,
    )


def _chrome_ext_simplemetal(name: str = "ID11_chrome"):
    return _mat(
        "ext_simplemetal",
        {
            em.COLOUR: (1.0, 1.0, 1.0, 0.0),
            materials.LIGHTING_METAL_F0: (0.5496, 0.5561, 0.5543, 1.0),
        },
        name=name,
    )


class TestPureMetalPredicate(unittest.TestCase):
    def test_shared_reexport_and_ndop_metal_branches(self) -> None:
        # int_ch1_normdiffuseopacity (IS_METAL=True, 2395847380 * 1559741323)
        ndop_alu = _mat(
            "int_ch1_normdiffuseopacity",
            {
                materials.LIGHTING_IS_METAL: True,
                materials.NDOP_METAL_BASE: (0.9132, 0.9215, 0.9245, 1.0),
                materials.NDOP_METAL_MULT: (1.0, 1.0, 1.0, 1.0),
            },
            name="screw_003",
        )
        self.assertTrue(materials.is_pure_metal_chrome({}, ndop_alu))
        self.assertTrue(vista.is_pure_metal_chrome({}, ndop_alu))
        self.assertEqual(
            materials._pure_metal_diffuse_f0({}, ndop_alu),
            vista._pure_metal_diffuse_f0({}, ndop_alu),
        )

        # w_int_ch1_normdiffuseopacity (IS_METAL=True, 2475239088 * 1559741323)
        w_ndop_alu = _mat(
            "w_int_ch1_normdiffuseopacity",
            {
                materials.LIGHTING_IS_METAL: True,
                materials.LIGHTING_METAL_F0: (0.9132, 0.9215, 0.9245, 1.0),
                materials.NDOP_METAL_MULT: (1.0, 1.0, 1.0, 1.0),
            },
            name="weldSeam",
        )
        self.assertTrue(materials.is_pure_metal_chrome({}, w_ndop_alu))

        # Dielectric NDOP (IS_METAL=False), dark metal (F0=0.45), and gold tint -> False.
        ndop_diel = _mat(
            "int_ch1_normdiffuseopacity",
            {
                materials.LIGHTING_IS_METAL: False,
                materials.NDOP_METAL_BASE: (0.9132, 0.9215, 0.9245, 1.0),
                materials.NDOP_METAL_MULT: (1.0, 1.0, 1.0, 1.0),
            },
        )
        ndop_dark = _mat(
            "int_ch1_normdiffuseopacity",
            {
                materials.LIGHTING_IS_METAL: True,
                materials.NDOP_METAL_BASE: (0.45, 0.45, 0.45, 1.0),
                materials.NDOP_METAL_MULT: (1.0, 1.0, 1.0, 1.0),
            },
        )
        ndop_gold = _mat(
            "int_ch1_normdiffuseopacity",
            {
                materials.LIGHTING_IS_METAL: True,
                materials.NDOP_METAL_BASE: (1.0, 0.766, 0.336, 1.0),
                materials.NDOP_METAL_MULT: (1.0, 1.0, 1.0, 1.0),
            },
        )
        self.assertFalse(materials.is_pure_metal_chrome({}, ndop_diel))
        self.assertFalse(materials.is_pure_metal_chrome({}, ndop_dark))
        self.assertFalse(materials.is_pure_metal_chrome({}, ndop_gold))

    def test_guards_against_paint_overrides_dielectrics_and_invalid_inputs(self) -> None:
        alu = _alu_m_ch2()
        self.assertTrue(materials.is_pure_metal_chrome({}, alu))

        # Primary paint and manufacturer solid overrides never route to chrome.
        alu_primary = _alu_m_ch2()
        alu_primary.primary_paint = True
        alu_mfr = _alu_m_ch2()
        alu_mfr.mfr_solid_override = True
        self.assertFalse(materials.is_pure_metal_chrome({}, alu_primary))
        self.assertFalse(materials.is_pure_metal_chrome({}, alu_mfr))

        # White carpaint_standard trim is never treated as bare metal.
        white_paint = _mat(
            "carpaint_standard",
            {
                materials.CARPAINT_BASE_COLOUR: (0.95, 0.95, 0.95, 1.0),
                materials.CARPAINT_METALLIC_F0: (0.913, 0.921, 0.925, 1.0),
            },
            name="ID07_white_trim",
        )
        self.assertFalse(materials.is_pure_metal_chrome({}, white_paint))

        # Satin dark dielectric (MER_XClass_18 ID15_metal_satin: F0=0.04) stays non-chrome.
        satin_diel = _mat(
            "ch2diffnormglossalphaemissive",
            {
                4015836681: (0.0015, 0.0015, 0.0015, 1.0),
                em.COLOUR: (1.0, 1.0, 1.0, 0.0),
                em.MULTIPLIER: (0.04, 0.04, 0.04, 1.0),
            },
            name="ID15_metal_satin",
        )
        self.assertFalse(materials.is_pure_metal_chrome({}, satin_diel))

        # Non-finite / negative / bool inputs fail closed.
        bad_nan = _mat(
            "ext_simplemetal",
            {em.COLOUR: (1.0, math.nan, 1.0, 1.0), materials.LIGHTING_METAL_F0: (0.9, 0.9, 0.9, 1.0)},
        )
        bad_bool = _mat(
            "ext_simplemetal",
            {em.COLOUR: (True, True, True, 1.0), materials.LIGHTING_METAL_F0: (0.9, 0.9, 0.9, 1.0)},
        )
        bad_neg = _mat(
            "int_simplediffuse",
            {
                1472405926: (-0.01, 0.0, 0.0, 1.0),
                materials.LIGHTING_METAL_F0: (0.9, 0.9, 0.9, 1.0),
                em.COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
        )
        self.assertFalse(materials.is_pure_metal_chrome({}, bad_nan))
        self.assertFalse(materials.is_pure_metal_chrome({}, bad_bool))
        self.assertFalse(materials.is_pure_metal_chrome({}, bad_neg))

    def test_interior_bare_metal_shaders_and_none_ns_fail_closed(self) -> None:
        # int_simplediffuse and int_ch2_simplenormalao_glossvar bare conductors.
        simp = _mat(
            "int_simplediffuse",
            {
                1472405926: (0.0048, 0.0048, 0.0048, 1.0),
                materials.LIGHTING_METAL_F0: (0.9132, 0.9215, 0.9245, 1.0),
                em.COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
        )
        gloss = _mat(
            "int_ch2_simplenormalao_glossvar",
            {
                1472405926: (0.0048, 0.0048, 0.0048, 1.0),
                materials.LIGHTING_METAL_F0: (0.55, 0.556, 0.554, 1.0),
                3222774398: (1.0, 1.0, 1.0, 1.0),
            },
        )
        self.assertTrue(materials.is_pure_metal_chrome(None, simp))
        self.assertTrue(materials.is_pure_metal_chrome(None, gloss))

        # Texture-dependent lerp with ns=None fails closed without raising.
        mapped = _mat(
            "m_ch1normglossalphaemissive",
            {
                em.COLOUR: (1.0, 1.0, 1.0, 1.0),
                em.MULTIPLIER: (0.9, 0.9, 0.9, 1.0),
                em.DIFFUSE_MAP: True,
                em.LERP: False,
                materials.METAL_TINT_MAP: _param(path="fake.swatchbin"),
            },
        )
        self.assertFalse(materials.is_pure_metal_chrome(None, mapped))


class TestExteriorMeshRoleRouting(unittest.TestCase):
    def test_exterior_rp11_and_rp38_promote_while_drivereye_only_stays_trim(self) -> None:
        sheets = Sheets({})
        m_rp11 = _mesh("trunkCustom_a_LOD0", render_pass=0x11)
        m_rp38 = _mesh("trunkCustom_a_LOD0", render_pass=0x38)

        tech11, ext11, def11 = materials._mesh_role(
            "Trunk", "trunkcustom", m_rp11, _alu_m_ch2(), [1], False, set(), sheets
        )
        self.assertEqual((tech11, ext11, def11), ("chrome", [1], False))

        tech38, ext38, def38 = materials._mesh_role(
            "Trunk", "trunkcustom", m_rp38, _alu_m_ch1_rp38(), [1], False, set(), sheets
        )
        self.assertEqual((tech38, ext38, def38), ("chrome", [1], False))

        # DriverEye-only (lods=[]) must NOT promote to chrome.
        tech_drv, ext_drv, def_drv = materials._mesh_role(
            "Doors", "doorlf", m_rp11, _chrome_ext_simplemetal(), [], True, set(), sheets
        )
        self.assertEqual((tech_drv, ext_drv, def_drv), ("dsf_trim_art", [], False))

    def test_higher_priority_roles_not_overridden(self) -> None:
        sheets = Sheets({})
        mesh = _mesh("body_a_LOD0", render_pass=0x11)

        # Cabin section falls back to "interior", never promoted.
        tech_cab, _, _ = materials._mesh_role("Dash", "dash", mesh, _alu_m_ch2(), [1], True, set(), sheets)
        self.assertEqual(tech_cab, "interior")

        # Named blackglass keeps black_glass.
        blk = _alu_m_ch2(name="blackglass")
        tech_blk, _, _ = materials._mesh_role("Chassis", "body", mesh, blk, [1], False, set(), sheets)
        self.assertEqual(tech_blk, "black_glass")

        # Lighting reflector housing keeps fh4_reflector (backing_technique runs first).
        refl = _mat(
            "lighting_ch1normlitertint",
            {
                materials.RTNT_F0: (0.9, 0.9, 0.9, 1.0),
                materials.RTNT_SW: False,
                1391041955: 0.9,
            },
            name="reflector_housing",
        )
        tech_ref, _, _ = materials._mesh_role("PrimaryLights", "bucket", mesh, refl, [1], False, set(), sheets)
        self.assertEqual(tech_ref, "fh4_reflector")

        # Primary paint keeps body_fh4.
        prim = _alu_m_ch2()
        prim.primary_paint = True
        tech_prim, _, _ = materials._mesh_role("Chassis", "body", mesh, prim, [1], False, set(), sheets)
        self.assertEqual(tech_prim, "body_fh4")


class TestViewSplitAndAtlasHygiene(unittest.TestCase):
    def test_view_roles_splits_shared_exterior_and_drivereye(self) -> None:
        sheets = Sheets({})
        sheets.cabin_routes = {}
        mesh = _mesh("wingMirrorL_a_LOD0", render_pass=0x11)
        mat = _chrome_ext_simplemetal("ID11_chrome")

        tech, ext, drv, cockpit, route, drv_tech = parts._view_roles(
            "Doors", "wingmirrorl", mesh, mat, [1, 2], True, set(), sheets, {}
        )
        self.assertEqual(tech, "chrome")
        self.assertEqual(drv_tech, "dsf_trim_art")
        self.assertEqual(ext, [1, 2])
        self.assertTrue(drv)
        self.assertIsNone(cockpit)
        self.assertIsNone(route)

        # Named ROLES["chrome"] stays "chrome" in both views (unchanged).
        named_chrome = _chrome_ext_simplemetal("chrome")
        t2, _, _, _, _, dt2 = parts._view_roles(
            "Doors", "wingmirrorl", mesh, named_chrome, [1], True, set(), sheets, {}
        )
        self.assertEqual(t2, "chrome")
        self.assertEqual(dt2, "chrome")

    def test_read_parts_exterior_chrome_atlas_hygiene_shared_drivereye_and_badge_precedence(self) -> None:
        # Three meshes in one model:
        # 0: exterior-only bare aluminum -> chrome, ZERO swatch cell allocated.
        # 1: shared exterior+DriverEye bare chrome -> exterior chrome, DriverEye dsf_trim_art + real swatch cell.
        # 2: exterior-only bare aluminum with badge route -> route.material wins over chrome.
        m_ext_only = _mesh("trunkCustom_a_LOD0", render_pass=0x11, lods=0x02)
        m_shared = _mesh("wingMirrorL_a_LOD0", render_pass=0x11, lods=0x02)
        m_shared.material_id = 1
        m_badged = _mesh("badge_a_LOD0", render_pass=0x38, lods=0x02)
        m_badged.material_id = 2

        mats = [
            _alu_m_ch2("ID10_metal_smooth"),
            _chrome_ext_simplemetal("ID11_chrome"),
            _alu_m_ch1_rp38("ID24_blackGlass"),
        ]
        bone = SimpleNamespace(name="root", parent_index=-1, transform=np.eye(4))
        model = SimpleNamespace(
            meshes=[m_ext_only, m_shared, m_badged],
            materials=mats,
            draw_groups=materials.EXTERIOR | materials.COCKPIT,
            attachment=(0, "body_a.modelbin"),
            skeleton=SimpleNamespace(bones=[bone]),
            uvs=[np.zeros((3, 2), dtype=float)],
        )

        xyz = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=float)
        nrm = np.array([[0.0, 0.0, 1.0]] * 3, dtype=float)
        idx = np.array([0, 1, 2], dtype=np.int64)
        fake_route = SimpleNamespace(
            material="ext_badge_0",
            uv=np.array([[0.1, 0.1], [0.2, 0.1], [0.1, 0.2]], dtype=float),
        )

        sheets = Sheets({})
        sheets.cabin_routes = {}
        sections, cabin, pivots = {}, {}, {}
        scene = SimpleNamespace(part_wheels=SimpleNamespace(models=[]))
        spec = SimpleNamespace(media="MER_XClass_18")
        selected = [
            (m_ext_only, "trunkcustom", mats[0], [1], False),
            (m_shared, "wingmirrorl", mats[1], [1], True),
            (m_badged, "badge", mats[2], [1], False),
        ]

        with (
            patch.object(parts, "models", return_value=[("Chassis", model, 0x02, 0, False)]),
            patch.object(parts, "selected_meshes", return_value=selected),
            patch.object(parts, "_plan_badges", return_value={id(m_badged): fake_route}),
            patch.object(parts, "dial_bindings", return_value={}),
            patch.object(parts, "_shared_rim", return_value=True),
            patch.object(parts.fh4_forzavista, "collect"),
            patch.object(parts.fh4_backing, "plan_stationary_inner_backing", return_value={}),
            patch.object(parts.fh4_backing, "collect", return_value=[]),
            patch.object(parts, "_window_panels", return_value=({}, set(), {})),
            patch.object(parts, "_door_origin", return_value=None),
            patch("dsfforza.convert.fh4.mesh.decode", return_value=(xyz, nrm, 0, idx)),
        ):
            parts.read_parts(
                None,
                scene,
                (None, None),
                spec,
                sheets,
                sections,
                cabin,
                pivots,
                has_clips=False,
                hidden=(),
                inputs={},
            )

        # Exterior subsections: m_ext_only -> chrome, m_badged -> ext_badge_0; mirrorL -> chrome.
        body_mats = [s.material for s in sections["body"].subsections]
        self.assertEqual(body_mats, ["chrome", "ext_badge_0"])
        self.assertEqual([s.material for s in sections["mirrorL"].subsections], ["chrome"])

        # DriverEye cabin subsection for shared mirrorL MUST stay dsf_trim_art with real swatch UV.
        self.assertEqual([s.material for s in cabin["mirrorL"].subsections], ["dsf_trim_art"])

        # Atlas hygiene: ONLY the shared DriverEye chrome swatch (196, 197, 196) was allocated;
        # the exterior-only aluminum (245, 246, 246) did NOT allocate a dead cell in sheets.cells!
        self.assertEqual(list(sheets.cells.keys()), [(196, 197, 196)])
        self.assertEqual(sheets.unresolved, set())


if __name__ == "__main__":
    unittest.main()
