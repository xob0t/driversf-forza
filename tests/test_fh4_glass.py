"""FH4 window and opaque glass shader routes. No media or Blender required."""

import unittest
from types import SimpleNamespace

from dsfforza.convert import fh4
from dsfforza.convert import forza_materials as fm


def material(name, shader):
    return SimpleNamespace(name=name, params=SimpleNamespace(shader_name=shader, parameters={}))


class WindowRoles(unittest.TestCase):
    def test_rear_transmission_survives_slot_aliases_and_clear_label(self):
        for name in ("ID21_gls_window", "windshield_gls", "gls_windows", "gls_clear"):
            with self.subTest(name=name):
                role = fh4.role("Windows", "glassr", material(name, "car_rearglass"))
                self.assertEqual(role, "window")
                self.assertEqual(fm.TECHNIQUES[role][0], fm.GLASS)

    def test_only_the_rear_pane_uses_the_new_transmission_route(self):
        # The Austin Seven also has car_rearglass on a bumper mesh.
        other = material("metal_ClearCoat_women", "car_rearglass")
        heater = material("gls_edge", "ch1_alphablend")
        self.assertEqual(fh4.role("BumperF", "bumperf", other), "dsf_trim_art")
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

    def test_opaque_shader_keeps_cabin_and_explicit_special_roles(self):
        dash = material("11_gls_limotint|dashstructurebezels_a", "car_limotintglass")
        mirror = material("mirrorleft", "car_limotintglass")
        self.assertEqual(fh4.role("Dash", "dashstructurebezels", dash), "interior")
        self.assertEqual(fh4.role("Doors", "wingmirrorl", mirror), "mirrorLeft")


class DriverDraws(unittest.TestCase):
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
        self.assertTrue(fh4.driver_draw("Windows", "glasslf", None, material("frame", "simplediffuse"), panes))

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
