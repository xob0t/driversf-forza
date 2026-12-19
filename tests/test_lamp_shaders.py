"""Offline unit tests for native Forza GPU lamp optics (GPCH shaders, MARP states,
MODL transparent ordering, SSIC injection, car_render multi-layer shading, upvh lint,
and release packaging). Runs with zero d3dx9_36.dll or game-asset dependency."""

from __future__ import annotations

import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza.build import package
from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert import lights
from dsfforza.convert.forza2dsf import entry as f2d_entry
from dsfforza.formats import carbin, chnk, upvh
from dsfforza.game import car_render as cr


def _leaf(tag: str, data: bytes) -> chnk.Entry:
    return chnk.Entry(tag, 0, len(data), 1, 2, None, None, payload=data)


def _container(tag: str, children: list[chnk.Entry]) -> chnk.Entry:
    return chnk.Entry(tag, 0, 0, 1, 2, None, children)


def _synthetic_ssic() -> tuple[io.BytesIO, chnk.Entry]:
    """Build a minimal valid SSIC chunk with DRSP[0] (empty GPCH container) and
    DRSP[4]/MDID (1 dummy UID) for testing inject_ssic_gpchs()."""
    drsp0 = _container("DRSP", [])
    drsp1 = _container("DRSP", [])
    drsp2 = _container("DRSP", [])
    drsp3 = _container("DRSP", [])
    mdid_data = b"\x11\x22\x33\x44\x55\x66\x77\x88"
    drsp4 = _container("DRSP", [_leaf("MDID", mdid_data)])
    ssic = _container("SSIC", [_container("MDXN", [drsp0, drsp1, drsp2, drsp3, drsp4])])
    return io.BytesIO(), ssic


def _synthetic_modl(n_parts: int = 1, lod_masks: tuple[int, ...] = (4,)) -> bytes:
    """Minimal host MODL payload with n_parts parts and empty submodel lists."""
    lod_table_off = 0x10 + n_parts * 0x60
    header = struct.pack("<4I", n_parts, n_parts * len(lod_masks), lod_table_off, 0)
    parts = bytearray()
    lod_table = bytearray()
    for p in range(n_parts):
        part_lod_off = lod_table_off + len(lod_table)
        rec = bytearray(0x60)
        struct.pack_into("<Q", rec, 0x00, 0x1000 + p)
        struct.pack_into("<II", rec, 0x48, len(lod_masks), part_lod_off)
        parts += rec
        for mask in lod_masks:
            lod_table += struct.pack("<4I", mask, 0, 0, 0)
    return bytes(header + parts + lod_table)


class TestManifestAndBytecode(unittest.TestCase):
    def test_manifest_matches_hlsl_and_fxb_blobs(self) -> None:
        errors = ls.verify_manifest()
        self.assertEqual(errors, [], f"Shader manifest out of date: {errors}")

    def test_hlsl_edit_without_recompile_fails_manifest_check(self) -> None:
        altered = dict(ls.HLSL_SOURCES)
        altered["FORZA_LensMultiply"] = altered["FORZA_LensMultiply"] + "\n// edited\n"
        with mock.patch.object(ls, "HLSL_SOURCES", altered):
            errors = ls.verify_manifest()
        self.assertTrue(
            any("FORZA_LensMultiply" in e and "HLSL changed" in e for e in errors),
            f"Expected HLSL mismatch error, got: {errors}",
        )

    def test_all_nine_fxb_blobs_exist_and_have_fx_2_0_magic(self) -> None:
        self.assertEqual(len(ls.SHADER_UIDS), 9)
        for name in ls.SHADER_UIDS:
            blob = ls.load_gpus(name)
            self.assertGreater(len(blob), 256, name)
            self.assertEqual(struct.unpack_from("<I", blob, 0)[0], 0xFEFF0901, f"{name}: bad fx_2_0 magic")

    def test_asi_header_matches_compiled_shaders_byte_for_byte(self) -> None:
        self.assertTrue(ls.ASI_HEADER_PATH.is_file(), f"missing {ls.ASI_HEADER_PATH}")
        expected = ls.format_asi_header()
        actual = ls.ASI_HEADER_PATH.read_text(encoding="utf-8")
        self.assertEqual(actual, expected, "tools/asi/src/lamp_shaders_data.h is out of sync with shaders/")

    def test_release_package_selects_shader_blobs_and_manifest(self) -> None:
        shader_files = [f"src/dsfforza/convert/shaders/{name}.fxb" for name in ls.SHADER_UIDS]
        shader_files.append("src/dsfforza/convert/shaders/manifest.json")
        selected = package.select([*package.FILES, *shader_files])
        for sf in shader_files:
            self.assertIn(sf, selected)


class TestForzaOpticsMath(unittest.TestCase):
    def test_pwl_to_srgb_lut_matches_xenos_transfer(self) -> None:
        lut = ls.PWL_TO_SRGB_LUT
        self.assertEqual(len(lut), 256)
        self.assertEqual(int(lut[0]), 0)
        self.assertEqual(int(lut[255]), 255)
        self.assertTrue(np.all(np.diff(lut.astype(np.int32)) >= 0))
        # Xenos PWLGammaToLinear(16) = 16/1023 = 0.01564 -> sRGB byte round(0.1321*255) = 34
        self.assertEqual(int(lut[16]), 34)

    def test_dsf_crc32_known_labels(self) -> None:
        h1 = ls.dsf_crc32("g_texDiffuseMap")
        h2 = ls.dsf_crc32("g_v4LensFilterScale")
        self.assertIsInstance(h1, int)
        self.assertNotEqual(h1, h2)
        self.assertTrue(0 < h1 <= 0xFFFFFFFF)
        self.assertEqual(h1, ls.dsf_crc32("g_texDiffuseMap"))

    def test_parse_lamp_settings_handles_malformed_xml_and_typos(self) -> None:
        xml = """
        <ShaderSettings>
          <!-- <detail_glass_red><DarkValues value="0.99"/></detail_glass_red> -->
          <detail_glass_red>
            <DarkValues value="0.5"/>
            <LightsValues value="1.2"/>
          </detail_glass_red>
          <detail_glass_clear>
            <GlassCOlor r="0.5" g="0.5" b="0.5" a="0.6"/>
          </wrong_closing_tag>
          <glass>
            <GlassMaxOpacity value="0.3"/>
            <GlassColor r="0.1" g="0.1" b="0.1" a="0.07"/>
          </glass>
        </ShaderSettings>
        """
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "ShaderSettings.xml").write_text(xml, encoding="utf-8")
            parsed = ls.parse_lamp_settings(Path(td))
        mul_red = ls.lens_mul_spec("detail_glass_red", parsed)
        self.assertAlmostEqual(mul_red.scale[0], 0.7, places=4)
        self.assertAlmostEqual(mul_red.bias[0], 0.5, places=4)
        self.assertEqual(mul_red.scale[1:], (1.0, 1.0))
        self.assertEqual(mul_red.bias[1:], (0.0, 0.0))

        mul_clr = ls.lens_mul_spec("detail_glass_clear", parsed)
        self.assertEqual(mul_clr.scale, (1.0, 1.0, 1.0))
        self.assertAlmostEqual(mul_clr.bias[0], 0.21404, places=4)

        cov = ls.cover_spec("glass", parsed)
        self.assertFalse(cov.is_textured)
        self.assertAlmostEqual(cov.glass_w, 0.07, places=4)
        self.assertAlmostEqual(cov.max_opacity, 0.3, places=4)
        self.assertEqual(cov.spec_amount, 0.0)

        cov_tex = ls.cover_spec("lights_glass", {})
        self.assertTrue(cov_tex.is_textured)
        self.assertAlmostEqual(cov_tex.spec_power, 128.0, places=2)
        self.assertAlmostEqual(cov_tex.spec_amount, 4.0, places=4)

    def test_parse_lamp_settings_ignores_trailing_block_after_root_close(self) -> None:
        # Matches DOD_126_ViperGTSR_03/ShaderSettings.xml (trailing <lights_glass> after </ShaderSettings>)
        xml = """
        <ShaderSettings>
          <glass><GlassMaxOpacity value="0.5"/></glass>
        </ShaderSettings>
          <lights_glass><GlassMaxOpacity value="0.87"/></lights_glass>
        """
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "ShaderSettings.xml").write_text(xml, encoding="utf-8")
            parsed = ls.parse_lamp_settings(Path(td))
        self.assertIn("glass", parsed)
        self.assertNotIn("lights_glass", parsed)

    def test_optics_shader_math_no_artificial_clamps_and_premul_cover(self) -> None:
        # P1.3: FORZA_LensMultiply passes LightValues > 1.5 verbatim (e.g. BMW_M6_13 LightValues=4.0)
        white = np.ones((4, 4, 4), np.float32)
        m_mul = cr.Material("optics_mul", white, np.ones(3, np.float32), optics=cr.Optics("mul", scale=(4.0, 1.0, 1.0)))
        flt = cr._shade_optics_mul(m_mul, np.array([[0.5, 0.5]], np.float32))
        self.assertAlmostEqual(float(flt[0, 0]), 4.0, places=4)

        # P1.3: FORZA_LensReflect unsaturated Fresnel clamps negative k to 0 (FOR_Explorer_10: -2.9 -> 0)
        m_refl = cr.Material(
            "optics_refl",
            None,
            np.ones(3, np.float32),
            optics=cr.Optics("refl", direct=0.1, glancing=0.4, fresnel_scale=11.0, fresnel_power=1.0),
        )
        n = np.array([[0.0, 0.0, 1.0]], np.float32)
        ray = np.array([[0.0, 0.0, -1.0]], np.float32)
        occ = np.array([1.0], np.float32)
        out_r = cr._shade_optics_refl(m_refl, n, ray, occ, cr.LIGHTINGS["day_lit"])
        self.assertTrue(np.allclose(out_r, 0.0))

        # P1.4: lights_glass multiplies env by tex.rgb (black texel -> 0 RGB) & couples specular into alpha
        black_tex = np.zeros((4, 4, 4), np.float32)
        m_lg = cr.Material(
            "optics_cover",
            black_tex,
            np.ones(3, np.float32),
            optics=cr.Optics(
                "cover",
                glass_color=(0.214, 0.214, 0.214, 0.0),
                paint_scale=1.0,
                max_opacity=1.0,
                f0=0.06016,
                fresnel_scalar=1.0,
                is_textured=True,
                spec_power=128.0,
                spec_intensity=4.0,
            ),
        )
        light = np.array([0.0, 0.0, 1.0], np.float32)
        uv = np.array([[0.5, 0.5]], np.float32)
        add_lg, through_lg = cr._shade_optics_cover(m_lg, light, n, uv, ray, occ, cr.LIGHTINGS["day_lit"])
        self.assertTrue(np.allclose(add_lg, 0.0), f"black lights_glass must emit 0 RGB, got {add_lg}")
        # SpecularAlignment (rdl=1, spec_amount=4) pushes a -> 1.0 so through -> 0.0
        self.assertAlmostEqual(float(through_lg[0, 0]), 0.0, places=4)

        # P2.3: premultiplied cover output is a^2 * coverRgb (not a*(2-a)*coverRgb)
        m_g0 = cr.Material(
            "optics_cover",
            None,
            np.ones(3, np.float32),
            optics=cr.Optics(
                "cover",
                glass_color=(1.0, 1.0, 1.0, 0.5),
                max_opacity=1.0,
                f0=0.0,
                fresnel_scalar=0.0,
                is_textured=False,
                spec_power=50.0,
                spec_intensity=0.0,
            ),
        )
        add_half, through_half = cr._shade_optics_cover(m_g0, light, n, uv, ray, occ, cr.LIGHTINGS["day_lit"])
        self.assertAlmostEqual(float(through_half[0, 0]), 0.25, places=4)
        # Compare a=0.5 vs a=1.0: premul ratio must equal (0.5)^2 / 1^2 = 0.25 (not 0.75)
        m_g1 = cr.Material(
            "optics_cover",
            None,
            np.ones(3, np.float32),
            optics=cr.Optics(
                "cover",
                glass_color=(1.0, 1.0, 1.0, 1.0),
                max_opacity=1.0,
                f0=0.0,
                fresnel_scalar=0.0,
                is_textured=False,
                spec_power=50.0,
                spec_intensity=0.0,
            ),
        )
        add_full, _ = cr._shade_optics_cover(m_g1, light, n, uv, ray, occ, cr.LIGHTINGS["day_lit"])
        self.assertAlmostEqual(float(add_half[0, 0] / add_full[0, 0]), 0.25, places=4)

    def test_is_lamp_cover_glass_separates_cabin_windows(self) -> None:
        win = set(dm.WINDOW_SECTIONS)
        self.assertTrue(ls.is_lamp_cover_glass("glassLHL", "glass", win))
        self.assertTrue(ls.is_lamp_cover_glass("glassRTL", "glass", win))
        self.assertTrue(ls.is_lamp_cover_glass("lexanRHL", "glass", win))
        self.assertTrue(ls.is_lamp_cover_glass("headlightL", "glass", win))
        self.assertFalse(ls.is_lamp_cover_glass("windscreen", "glass", win))
        self.assertFalse(ls.is_lamp_cover_glass("windowL", "glass", win))
        self.assertFalse(ls.is_lamp_cover_glass("glassLHL", "window", win))


class TestGpchAndSsicInjection(unittest.TestCase):
    def test_build_gpch_entries_structure(self) -> None:
        entries = ls.build_gpch_entries()
        self.assertEqual(set(entries), set(ls.SHADER_UIDS))
        self.assertEqual(len(entries), 9)
        for name, (uid, gpch) in entries.items():
            self.assertEqual(len(uid), 8)
            self.assertEqual(gpch.tag, "GPCH")
            tags = [c.tag for c in gpch.children]
            self.assertEqual(tags, ["GPCI", "GPVD", "GPPM", "GPTS", "GPUS"], name)
            self.assertEqual(gpch.children[0].payload[:8], uid)
            self.assertEqual(struct.unpack_from("<I", gpch.children[4].payload, 0)[0], 0xFEFF0901)

    def test_inject_ssic_gpchs_is_idempotent(self) -> None:
        stream, ssic = _synthetic_ssic()
        added1 = ls.inject_ssic_gpchs(stream, ssic)
        self.assertEqual(added1, 9)
        drsp0 = ssic.children[0].children[0]
        drsp4 = ssic.children[0].children[4]
        mdid = drsp4.children[0].payload
        self.assertEqual(len(drsp0.children), 9)
        self.assertEqual(len(mdid), 10 * 8)  # 1 original + 9 active custom GPCHs
        uids = {mdid[i : i + 8] for i in range(0, len(mdid), 8)}
        self.assertTrue(uids >= ls.ALL_GPCH_UIDS)

        added2 = ls.inject_ssic_gpchs(stream, ssic)
        self.assertEqual(added2, 0)
        self.assertEqual(len(drsp0.children), 9)
        self.assertEqual(len(drsp4.children[0].payload), 10 * 8)


class TestModlOrderingAndTwins(unittest.TestCase):
    def test_rebuild_modl_orders_transparent_0_to_t_minus_1(self) -> None:
        mul_uid = b"\x01\x00\x00\x00\x00\x00\x00\x01"
        refl_uid = b"\x02\x00\x00\x00\x00\x00\x00\x01"
        cov_uid = b"\x03\x00\x00\x00\x00\x00\x00\x01"
        win_uid = dm.GLASS_TEMPLATES[0]
        op_uid = b"\xaa\xbb\xcc\xdd\xee\xff\x00\x11"

        s_op = f2d_entry.NewSub(b"\x10" * 8, op_uid, 32, 0, 0, 3, flag=0)
        s_win = f2d_entry.NewSub(b"\x11" * 8, win_uid, 28, 0, 3, 3, flag=7)
        s_cov = f2d_entry.NewSub(b"\x12" * 8, cov_uid, 32, 0, 6, 3, flag=7)
        s_mul = f2d_entry.NewSub(b"\x13" * 8, mul_uid, 32, 0, 9, 3, flag=7)
        s_refl = f2d_entry.NewSub(b"\x14" * 8, refl_uid, 32, 0, 9, 3, flag=7)

        modl = f2d_entry.rebuild_modl(
            _synthetic_modl(1, (4,)),
            {0: {4: [s_op, s_win, s_cov, s_mul]}},
            sub_twins={s_mul.uid: s_refl},
            optics_order={mul_uid: 0, refl_uid: 1, cov_uid: 2},
        )
        cnt, off = struct.unpack_from("<II", modl, 0x10 + 0x48)
        self.assertEqual(cnt, 1)
        mask, n_subs, uid_off, extra_off = struct.unpack_from("<4I", modl, off)
        self.assertEqual(mask, 4)
        self.assertEqual(n_subs, 5)
        uids = [modl[uid_off + i * 8 : uid_off + (i + 1) * 8] for i in range(n_subs)]
        flags = [struct.unpack_from("<I", modl, extra_off + i * 4)[0] for i in range(n_subs)]
        self.assertEqual(uids, [s_mul.uid, s_refl.uid, s_cov.uid, s_win.uid, s_op.uid])
        self.assertEqual(flags, [7, 7, 7, 7, 0])

    def test_rebuild_modl_raises_when_transparent_ge_16(self) -> None:
        cov_uid = b"\x03\x00\x00\x00\x00\x00\x00\x01"
        subs = [f2d_entry.NewSub(struct.pack("<Q", i + 1), cov_uid, 32, 0, i * 3, 3, flag=7) for i in range(16)]
        with self.assertRaises(ValueError):
            f2d_entry.rebuild_modl(
                _synthetic_modl(1, (4,)),
                {0: {4: subs}},
                optics_order={cov_uid: 2},
            )


class TestCarRenderOptics(unittest.TestCase):
    def test_multilayer_mul_refl_cover_compositing_and_energy_conservation(self) -> None:
        def quad(z: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
            p = np.array(
                [
                    [[-0.5, -0.5, z], [0.5, -0.5, z], [0.5, 0.5, z]],
                    [[-0.5, -0.5, z], [0.5, 0.5, z], [-0.5, 0.5, z]],
                ],
                np.float32,
            )
            n = np.broadcast_to(np.array([0.0, 0.0, 1.0], np.float32), p.shape).copy()
            uv = np.array(
                [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]], [[0.0, 0.0], [1.0, 1.0], [0.0, 1.0]]],
                np.float32,
            )
            ao = np.ones((2, 3), np.float32)
            return p, n, uv, ao

        p0, n0, u0, a0 = quad(0.0)
        p1, n1, u1, a1 = quad(0.2)
        p2, n2, u2, a2 = quad(0.2)  # exact same depth as mul
        p3, n3, u3, a3 = quad(0.4)

        white_tex = np.ones((4, 4, 4), np.float32)
        m_opaque = cr.Material(
            "lights", white_tex, np.ones(3, np.float32), shading=cr.dsf_shading("lights"), emissive=True
        )
        m_mul = cr.Material(
            "optics_mul",
            white_tex,
            np.ones(3, np.float32),
            optics=cr.Optics("mul", scale=(0.5, 0.0, 0.0), bias=(0.0, 0.0, 0.0)),
        )
        m_refl = cr.Material(
            "optics_refl",
            None,
            np.ones(3, np.float32),
            optics=cr.Optics("refl", direct=0.1, glancing=0.4, fresnel_scale=1.0, fresnel_power=5.0),
        )
        m_cov = cr.Material(
            "optics_cover",
            None,
            np.ones(3, np.float32),
            optics=cr.Optics(
                "cover",
                glass_color=(0.01, 0.01, 0.01, 0.30),
                max_opacity=1.0,
                f0=0.31409,
                fresnel_scalar=0.6,
                is_textured=False,
            ),
        )
        scene = cr.Scene(
            np.concatenate([p0, p1, p2, p3]),
            np.concatenate([n0, n1, n2, n3]),
            np.concatenate([u0, u1, u2, u3]),
            np.concatenate([a0, a1, a2, a3]),
            np.array([0, 0, 1, 1, 2, 2, 3, 3], np.int32),
            [m_opaque, m_mul, m_refl, m_cov],
            lamp=np.array([0, 0, -1, -1, -1, -1, -1, -1], np.int32),
            lamps=[cr.LampInfo(0x18, 6)],
        )
        cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 2.0), look=(0.0, 0.0, -1.0), fov=60.0)
        view = cr._View(scene, cam, 32, 32)
        frame = cr.rasterize(scene, view)
        center = 16 * 32 + 16
        center_mats = []
        for on, gtri in frame.layers:
            idx = np.flatnonzero(on == center)
            if len(idx):
                center_mats.append(int(scene.mat[gtri[idx[0]]]))
        self.assertEqual(center_mats, [3, 2, 1])

        lt = cr.LIGHTINGS["day_lit"]
        lamp_rgb = cr.dsf_lamp_rgb(scene.lamps, lt)
        c_lit, _ = cr.shade(scene, frame, lt, lamp_rgb, shadow=False)
        c_off, _ = cr.shade(scene, frame, lt, None, shadow=False)
        delta_r = float(c_lit[center, 0] - c_off[center, 0])
        a_cov = min(0.30 + 0.6 * 0.31409, 1.0)
        expected = float(lamp_rgb[0, 0]) * 0.5 * (1.0 - a_cov) ** 2
        self.assertAlmostEqual(delta_r, expected, places=3)

    def test_rasterize_respects_exact_modl_trans_order(self) -> None:
        """MODL extra=0x7 submodels composite in exact archive order 0..T-1 regardless of Z."""

        def quad(z: float):
            p = np.array(
                [
                    [[-0.5, -0.5, z], [0.5, -0.5, z], [0.5, 0.5, z]],
                    [[-0.5, -0.5, z], [0.5, 0.5, z], [-0.5, 0.5, z]],
                ],
                np.float32,
            )
            n = np.broadcast_to(np.array([0.0, 0.0, 1.0], np.float32), p.shape).copy()
            uv = np.zeros((2, 3, 2), np.float32)
            ao = np.ones((2, 3), np.float32)
            return p, n, uv, ao

        # Deliberately put trans_order=0 (mul) closer than trans_order=2 (cover) to prove
        # exact archive submodel order overrides depth sorting.
        p_op, n_op, u_op, a_op = quad(0.0)
        p_m0, n_m0, u_m0, a_m0 = quad(0.5)
        p_m1, n_m1, u_m1, a_m1 = quad(0.3)
        p_m2, n_m2, u_m2, a_m2 = quad(0.2)
        mats = [
            cr.Material("lights", None, np.ones(3, np.float32), emissive=True),
            cr.Material("optics_mul", None, np.ones(3, np.float32), optics=cr.Optics("mul")),
            cr.Material("optics_refl", None, np.ones(3, np.float32), optics=cr.Optics("refl")),
            cr.Material("optics_cover", None, np.ones(3, np.float32), optics=cr.Optics("cover")),
        ]
        scene = cr.Scene(
            np.concatenate([p_op, p_m0, p_m1, p_m2]),
            np.concatenate([n_op, n_m0, n_m1, n_m2]),
            np.concatenate([u_op, u_m0, u_m1, u_m2]),
            np.concatenate([a_op, a_m0, a_m1, a_m2]),
            np.array([0, 0, 1, 1, 2, 2, 3, 3], np.int32),
            mats,
            trans_order=np.array([-1, -1, 0, 0, 1, 1, 2, 2], np.int32),
        )
        cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 2.0), look=(0.0, 0.0, -1.0), fov=60.0)
        frame = cr.rasterize(scene, cr._View(scene, cam, 16, 16))
        center = 8 * 16 + 8
        # frame.layers is stored last-drawn-first (reversed by shade()), so [3, 2, 1] -> draws 0, 1, 2
        got = [
            int(scene.mat[gtri[np.flatnonzero(on == center)[0]]]) for on, gtri in frame.layers if (on == center).any()
        ]
        self.assertEqual(got, [3, 2, 1])


class TestLampPlanNativeFallback(unittest.TestCase):
    @staticmethod
    def _make_section(name: str, subs_spec: list[tuple[str, int, tuple[float, float, float]]]) -> carbin.Section:
        verts: list[carbin.Vertex] = []
        subs: list[carbin.SubSection] = []
        for mat, lod, (x, y, z) in subs_spec:
            base = len(verts)
            for dx, dy in ((-0.05, -0.05), (0.05, -0.05), (0.0, 0.05)):
                verts.append(carbin.Vertex((x + dx, y + dy, z), (0.5, 0.5), (0.5, 0.5), (0.0, 0.0, -1.0)))
            subs.append(carbin.SubSection(mat, lod, 4, (0.0, 1.0, 0.0, 1.0), [base, base + 1, base + 2]))
        return carbin.Section(
            name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), lod_vertices=verts, subsections=subs
        )

    def test_unused_lod2_lens_does_not_suppress_lod1_reflector_headlamp(self) -> None:
        """P1.2: CHE_3_CorvetteC5R_04 / MER_CLKGTR_98 pattern — LOD2 clear lens is outside
        drawn_lods {1,3,4,5}; LOD1 reflector behind native LOD1 cover must still light HEAD."""
        sec = self._make_section(
            "headlightL",
            [
                ("detail_glass_clear", 1, (0.6, 0.5, -2.0)),
                ("detail_glass_clear", 2, (0.6, 0.5, -2.0)),  # unused LOD2!
                ("textured_reflector", 1, (0.6, 0.5, -1.9)),
            ],
        )

        class _Place:
            def point(self, p):
                return (p[0], p[1], -p[2])

            def normal(self, n):
                return (n[0], n[1], -n[2])

        native = frozenset({id(sec.subsections[0])})  # only drawn LOD1 lens is native
        plan = lights.LampPlan.build([sec], _Place(), 0.0, native_lenses=native, drawn_lods=frozenset({1, 3, 4, 5}))
        lod1_head = [
            k for (sid, _), k in plan.tri_lamp.items() if sid == id(sec.subsections[2]) and k[0] == lights.HEAD
        ]
        self.assertEqual(len(lod1_head), 1)
        self.assertEqual(plan.fallback_lenses, set())

    def test_cover_only_headlamp_falls_back_instead_of_losing_lamp(self) -> None:
        """P1.2: MIT_HKS_06 pattern — cover-only headlamp with zero opaque backing preserves
        the lamp and reports the cover in plan.fallback_lenses."""
        sec = self._make_section("headlightL", [("glass", 1, (0.6, 0.5, -2.0))])

        class _Place:
            def point(self, p):
                return (p[0], p[1], -p[2])

            def normal(self, n):
                return (n[0], n[1], -n[2])

        native = frozenset({id(sec.subsections[0])})
        plan = lights.LampPlan.build([sec], _Place(), 0.0, native_lenses=native, drawn_lods=frozenset({1, 3, 4, 5}))
        self.assertIn((id(sec.subsections[0]), 0), plan.tri_lamp)
        self.assertIn(id(sec.subsections[0]), plan.fallback_lenses)


class TestUpvhOpticsLint(unittest.TestCase):
    def _make_maco(
        self,
        name: str,
        gp_uid: bytes,
        mahe_uid: bytes,
        *,
        src_blend: int = ls.RS_BLEND_DESTCOLOR,
        dst_blend: int = ls.RS_BLEND_ZERO,
        zwrite: int = 0,
    ) -> chnk.Entry:
        def rs(pname: str, val: int, ptype: int = 11) -> chnk.Entry:
            buf = bytearray(56)
            nb = pname.encode("latin-1")[:31]
            buf[: len(nb)] = nb
            struct.pack_into("<I", buf, 36, val)
            struct.pack_into("<I", buf, 48, ptype)
            return _leaf("MARP", bytes(buf))

        mahe = _leaf("MAHE", mahe_uid + bytes(8))
        matx = _leaf("MATX", name.encode("latin-1") + b"\0")
        marh_data = bytearray(40)
        pass_hash = next(iter(ls.COLOUR_PASSES - ls.DAMAGED_COLOUR_PASSES))
        struct.pack_into("<I", marh_data, 0, pass_hash)
        marh_data[16:24] = gp_uid
        marh = _leaf("MARH", bytes(marh_data))
        marps = [
            rs("rs_alphablendenable", 1),
            rs("rs_srcblend", src_blend),
            rs("rs_destblend", dst_blend),
            rs("rs_blendfunction", ls.RS_BLENDOP_ADD),
            rs("rs_cullmode", ls.RS_CULL_CW),
            rs("rs_zwriteenable", zwrite),
            rs("SortMode", 1, ptype=10),
            _leaf("MARP", ls.marp_tex("g_texDecalNormalMap", ls.SHARED_DECAL_NORMAL_UID)),
            _leaf("MARP", ls.marp_float("g_fDamageEnabled", 0.0)),
        ]
        marc = _container("MARC", [marh, *marps])
        return _container("MACO", [mahe, matx, marc])

    def test_lint_lamp_optics_pass_and_failures(self) -> None:
        stream, ssic = _synthetic_ssic()
        ls.inject_ssic_gpchs(stream, ssic)

        mul_mat_uid = b"\x11\x00\x00\x00\x00\x00\x00\x01"
        refl_mat_uid = b"\x22\x00\x00\x00\x00\x00\x00\x01"
        cov_mat_uid = b"\x33\x00\x00\x00\x00\x00\x00\x01"
        op_mat_uid = b"\x44\x00\x00\x00\x00\x00\x00\x01"

        def build_modl_and_sbmcs(subs: list[tuple[bytes, int, int]]) -> tuple[bytes, list[chnk.Entry]]:
            """subs: [(mat_uid, first_index, extra_flag)]"""
            n = len(subs)
            lod_off = 0x70
            uid_off = 0x80
            ext_off = uid_off + n * 8
            buf = bytearray(ext_off + n * 4)
            struct.pack_into("<I", buf, 0, 1)
            struct.pack_into("<II", buf, 0x10 + 0x48, 1, lod_off)
            struct.pack_into("<4I", buf, lod_off, 4, n, uid_off, ext_off)
            sbmcs: list[chnk.Entry] = []
            for i, (muid, first_idx, fl) in enumerate(subs):
                suid = struct.pack("<Q", i + 1)
                struct.pack_into("<8s", buf, uid_off + i * 8, suid)
                struct.pack_into("<I", buf, ext_off + i * 4, fl)
                sbbh = bytearray(0x40)
                sbbh[0:8] = suid
                sbbh[8:16] = muid
                sbbh[16:24] = b"\xaa" * 8
                struct.pack_into("<I", sbbh, 0x20, 0)
                sbbh[0x30:0x38] = b"\xbb" * 8
                struct.pack_into("<II", sbbh, 0x38, first_idx, 3)
                sbmcs.append(_container("SBMC", [_leaf("SBBH", bytes(sbbh))]))
            return bytes(buf), sbmcs

        def run_lint(maco_list: list[chnk.Entry], subs: list[tuple[bytes, int, int]]) -> list[tuple[bool, str]]:
            modl_b, sbmcs = build_modl_and_sbmcs(subs)
            vehc = _container("VEHC", [_container("MDXN", [_container("DRSP", [*maco_list, *sbmcs])])])
            ctx = upvh.LintContext(stream, [ssic])
            rows: list[tuple[bool, str]] = []
            upvh._lint_lamp_optics(ctx, {0: vehc}, {0: modl_b}, lambda ok, msg: rows.append((ok, msg)))
            return rows

        m_mul = self._make_maco("R:\\FORZA_LensMultiply_0.matxml", ls.UID_LENS_MUL, mul_mat_uid)
        m_refl = self._make_maco(
            "R:\\FORZA_LensReflect_0.matxml",
            ls.UID_LENS_REFL_FULL,
            refl_mat_uid,
            src_blend=ls.RS_BLEND_ONE,
            dst_blend=ls.RS_BLEND_ONE,
        )
        m_cov = self._make_maco(
            "R:\\FORZA_LampCover_0.matxml",
            ls.UID_LAMP_COVER_FULL,
            cov_mat_uid,
            src_blend=ls.RS_BLEND_ONE,
            dst_blend=ls.RS_BLEND_INVSRCALPHA,
        )
        ok_rows = run_lint(
            [m_mul, m_refl, m_cov],
            [(mul_mat_uid, 0, 7), (refl_mat_uid, 0, 7), (cov_mat_uid, 3, 7), (op_mat_uid, 6, 0)],
        )
        self.assertEqual(len(ok_rows), 3)
        self.assertTrue(all(ok for ok, _ in ok_rows), ok_rows)

        # Missing GPCH UID
        bad_gpch = run_lint(
            [self._make_maco("R:\\FORZA_LensMultiply_0.matxml", b"\xde\xad\xbe\xef\x00\x00\x00\x00", mul_mat_uid)],
            [(mul_mat_uid, 0, 7), (op_mat_uid, 6, 0)],
        )
        self.assertFalse(bad_gpch[0][0])

        # Wrong blend enum for FORZA_LampCover (SRCALPHA instead of ONE premul)
        bad_blend = run_lint(
            [
                self._make_maco(
                    "R:\\FORZA_LampCover_0.matxml",
                    ls.UID_LAMP_COVER_FULL,
                    cov_mat_uid,
                    src_blend=ls.RS_BLEND_SRCALPHA,
                    dst_blend=ls.RS_BLEND_INVSRCALPHA,
                )
            ],
            [(cov_mat_uid, 3, 7), (op_mat_uid, 6, 0)],
        )
        self.assertFalse(bad_blend[1][0])

        # Out-of-order transparent pass ranks (refl before mul)
        bad_rank = run_lint(
            [m_mul, m_refl],
            [(refl_mat_uid, 0, 7), (mul_mat_uid, 0, 7), (op_mat_uid, 6, 0)],
        )
        self.assertFalse(bad_rank[2][0])

        # Mismatched twin mul/refl slices
        bad_twin = run_lint(
            [m_mul, m_refl],
            [(mul_mat_uid, 0, 7), (refl_mat_uid, 9, 7), (op_mat_uid, 6, 0)],
        )
        self.assertFalse(bad_twin[2][0])

        # Too many transparent submodels (>= 16)
        bad_t = run_lint([m_cov], [(cov_mat_uid, i * 3, 7) for i in range(16)] + [(op_mat_uid, 99, 0)])
        self.assertFalse(bad_t[2][0])

        # P2.3: All-flag-5 optics submodels rejected
        bad_all5 = run_lint(
            [m_mul, m_refl],
            [(mul_mat_uid, 0, 5), (refl_mat_uid, 0, 5), (op_mat_uid, 6, 0)],
        )
        self.assertFalse(bad_all5[2][0])

        # P2.3: Flag-5 cover alongside flag-7 mul/refl rejected
        bad_cov5 = run_lint(
            [m_mul, m_refl, m_cov],
            [(mul_mat_uid, 0, 7), (refl_mat_uid, 0, 7), (cov_mat_uid, 3, 5), (op_mat_uid, 6, 0)],
        )
        self.assertFalse(bad_cov5[2][0])

        # P2.3: Duplicated refl twins sharing one mul slice rejected (must be 1-to-1 bijection)
        bad_dup_refl = run_lint(
            [m_mul, m_refl],
            [(mul_mat_uid, 0, 7), (refl_mat_uid, 0, 7), (refl_mat_uid, 0, 7), (op_mat_uid, 6, 0)],
        )
        self.assertFalse(bad_dup_refl[2][0])


class TestReviewFixes(unittest.TestCase):
    def test_dsfcar_requires_lamp_shaders_and_check_plugin(self) -> None:
        """P1.1: car.sp referencing FORZA_* v4 GPCH requires archive.lamp_shaders_v4; check_plugin enforces it."""
        import tempfile

        from dsfforza.build import car_manager, dsfcar

        def make_car_sp(gp_uid: bytes) -> bytes:
            marh_data = bytearray(40)
            struct.pack_into("<I", marh_data, 0, next(iter(ls.COLOUR_PASSES)))
            marh_data[16:24] = gp_uid
            marc = _container("MARC", [_leaf("MARH", bytes(marh_data))])
            maco = _container("MACO", [marc])
            vehc = _container("VEHC", [_container("MDXN", [_container("DRSP", [maco])])])
            root = _container("ROOT", [vehc])
            out = io.BytesIO()
            chnk.write_chunk(out, None, root.children)
            return out.getvalue()

        self.assertTrue(dsfcar._car_sp_uses_lamp_shaders(make_car_sp(ls.UID_LENS_MUL)))
        self.assertTrue(dsfcar._car_sp_uses_lamp_shaders(make_car_sp(ls.UID_LAMP_COVER_FULL)))
        self.assertTrue(dsfcar._car_sp_uses_lamp_shaders(make_car_sp(ls.UID_LAMP_BACKING_FULL)))
        self.assertTrue(dsfcar._car_sp_uses_lamp_shaders(make_car_sp(ls.UID_LAMP_GLASS_FULL)))
        self.assertFalse(dsfcar._car_sp_uses_lamp_shaders(make_car_sp(b"\x01\x02\x03\x04\x05\x06\x07\x08")))

        with tempfile.TemporaryDirectory() as tmp:
            old_asi = Path(tmp) / "old.asi"
            old_asi.write_bytes(b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages\0")
            with self.assertRaises(SystemExit) as ctx:
                car_manager.check_plugin(
                    old_asi, ["archive.packages", "archive.ids", "archive.lamp_shaders_v4"], "test"
                )
            self.assertIn("archive.lamp_shaders_v4", str(ctx.exception))

            v3_asi = Path(tmp) / "v3.asi"
            v3_asi.write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages archive.lamp_shaders_v3\0"
            )
            with self.assertRaises(SystemExit) as ctx_v3:
                car_manager.check_plugin(v3_asi, ["archive.packages", "archive.ids", "archive.lamp_shaders_v4"], "test")
            self.assertIn("archive.lamp_shaders_v4", str(ctx_v3.exception))

            new_asi = Path(tmp) / "new.asi"
            new_asi.write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages lua.bootstrap archive.lamp_shaders_v4\0"
            )
            car_manager.check_plugin(new_asi, ["archive.packages", "archive.ids", "archive.lamp_shaders_v4"], "test")

    def test_cover_diffuse_matches_decoded_forza_equations(self) -> None:
        """P1.3: Plain glass uses GlassColor*(0.4 + 0.6*hl) (no ambient/sun colour); lights_glass has zero ambient."""
        n = np.array([[0.0, 0.0, 1.0]], np.float32)
        ray = np.array([[0.0, 0.0, -1.0]], np.float32)
        light = np.array([0.0, 0.0, 1.0], np.float32)  # hl = 1.0
        uv = np.array([[0.5, 0.5]], np.float32)
        occ = np.array([1.0], np.float32)
        lit_lo = cr.Lighting(key=0.5, ambient=0.0, env=0.0)
        lit_hi = cr.Lighting(key=2.0, ambient=5.0, env=0.0)

        # Plain glass: diffuse = GlassColor * (0.4 + 0.6 * hl) = GlassColor * 1.0, invariant to ambient/key
        opt_plain = cr.Optics(
            "cover",
            is_textured=False,
            glass_color=(0.2, 0.1, 0.05, 0.5),
            f0=0.0,
            fresnel_scalar=0.0,
            max_opacity=1.0,
            spec_intensity=0.0,
        )
        m_plain = cr.Material("optics_cover", None, np.ones(3, np.float32), optics=opt_plain)
        add_lo, _ = cr._shade_optics_cover(m_plain, light, n, uv, ray, occ, lit_lo)
        add_hi, _ = cr._shade_optics_cover(m_plain, light, n, uv, ray, occ, lit_hi)
        np.testing.assert_allclose(add_lo, add_hi, atol=1e-6)
        # At a = 0.5, premul add = a^2 * GlassColor * (0.4 + 0.6 * 1.0) = 0.25 * (0.2, 0.1, 0.05)
        np.testing.assert_allclose(add_lo[0], [0.05, 0.025, 0.0125], atol=1e-5)

        # Textured lights_glass: zero SH ambient (invariant to ambient when key is fixed)
        tex = np.full((2, 2, 4), [255, 128, 64, 255], np.uint8)
        opt_tex = cr.Optics(
            "cover",
            is_textured=True,
            paint_scale=1.0,
            glass_color=(1.0, 1.0, 1.0, 0.5),
            f0=0.0,
            fresnel_scalar=0.0,
            max_opacity=1.0,
            spec_intensity=0.0,
        )
        m_tex = cr.Material("optics_cover", tex, np.ones(3, np.float32), optics=opt_tex)
        t_amb0, _ = cr._shade_optics_cover(m_tex, light, n, uv, ray, occ, cr.Lighting(key=1.0, ambient=0.0, env=0.0))
        t_amb9, _ = cr._shade_optics_cover(m_tex, light, n, uv, ray, occ, cr.Lighting(key=1.0, ambient=9.0, env=0.0))
        np.testing.assert_allclose(t_amb0, t_amb9, atol=1e-6)

    def test_peel_modl_ordered_keeps_all_overlapping_fragments_in_submodel(self) -> None:
        """P2.2: Overlapping front-facing triangles within one trans_order submodel are all composited."""
        gk = np.array([10, 10, 10, 20], np.int32)
        gw = np.array([0.8, 0.7, 0.6, 0.9], np.float32)
        gt = np.array([2, 5, 8, 3], np.int32)
        gord = np.array([0, 0, 0, 0], np.int32)
        layers = cr._peel_modl_ordered(gord, gk, gw, gt, size=64, layers=4)
        # All 3 fragments on pixel 10 survive (reversed so shade() draws tri 2, then 5, then 8)
        got_p10 = [int(gtri[np.flatnonzero(on == 10)[0]]) for on, gtri in reversed(layers) if (on == 10).any()]
        self.assertEqual(got_p10, [2, 5, 8])

    def test_native_lens_filter_grid_accumulates_overlapping_layers(self) -> None:
        """P2.2: Two overlapping front-facing multiply lenses on the same pixel multiply together."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm

        # Solid grey texel whose PWL linear value is ~0.5 -> two layers should give ~0.25
        # Byte 186 in PWL: (4*186 - 256)/1023 = 488/1023 = 0.47703
        raw = bytes([186, 186, 186, 255] * 4)

        class _Atlases:
            def get(self, _fam):
                return (2, 2, raw)

        t = dm.Texturing(Path(), native_optics=True)
        t.atlases = _Atlases()
        t.families = (fm.LIGHTS, fm.LIGHTS_RAW)
        t.optics_mul_specs = [
            ls.LensMulSpec(
                scale=(1.0, 1.0, 1.0),
                bias=(0.0, 0.0, 0.0),
                direct=0.0,
                glancing=0.0,
                fresnel_scale=1.0,
                fresnel_power=1.0,
                fresnel_bias_a=0.0,
            )
        ]
        # Rear (+z) front-facing CCW triangles: area > 0
        tri1 = [(0.0, 0.0, 2.0), (0.1, 0.0, 2.0), (0.0, 0.1, 2.0)]
        tri2 = [(0.0, 0.0, 2.1), (0.1, 0.0, 2.1), (0.0, 0.1, 2.1)]
        uvs = [(0.5, 0.5), (0.5, 0.5), (0.5, 0.5)]
        t.native_lens_tris = [(1, tri1, uvs, 0, 100), (1, tri2, uvs, 0, 101)]
        H, W = 32, 32
        hit = np.ones((H, W), dtype=bool)
        depth_opaque = np.full((H, W), 1.5, dtype=np.float64)
        view = ((np.zeros(1, int), np.zeros(1, int)), hit, (0.0, 0.0), dm.VISIBLE_STEP, depth_opaque)
        got = t._native_lens_filter_grid(view, front=False)
        self.assertIsNotNone(got)
        grid_flt, covered = got
        self.assertTrue(covered[2, 2])
        expected_one = float(dm._pwl_lin_lut()[186])
        np.testing.assert_allclose(grid_flt[2, 2, 0], expected_one**2, atol=1e-6)

    def test_drop_native_optics_routes_fallback_back_to_lights_with_glow(self) -> None:
        """P1.2: Reverted detail_glass_red fallback moves from LIGHTS_RAW back to LIGHTS with non-zero glow alpha."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm

        # Left half of 8x8 LIGHTS atlas: detail_glass_red lens (red, raw alpha=0)
        # Right half of 8x8 LIGHTS atlas: fogred backing lamp (red, glow alpha=180)
        arr = np.zeros((8, 8, 4), dtype=np.uint8)
        arr[:, :4] = [200, 10, 10, 0]
        arr[:, 4:] = [240, 20, 20, 180]
        lights_buf = bytearray(arr.tobytes())
        raw_buf = bytearray(arr.tobytes())

        class _Atlases:
            def get(self, fam):
                return (8, 8, raw_buf if fam == fm.LIGHTS_RAW else lights_buf)

        verts = [
            # Fallback detail_glass_red at z = 2.0 (UV in left half [0..0.45])
            carbin.Vertex((0.0, 0.0, 2.0), (0.05, 0.05), (0.05, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.2, 0.0, 2.0), (0.45, 0.05), (0.45, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.2, 2.0), (0.05, 0.45), (0.05, 0.45), (0.0, 0.0, 1.0)),
            # Backing fogred at z = 1.98 behind it (UV in right half [0.55..0.95])
            carbin.Vertex((-0.05, -0.05, 1.98), (0.55, 0.05), (0.55, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.3, -0.05, 1.98), (0.95, 0.05), (0.95, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.05, 0.3, 1.98), (0.55, 0.95), (0.55, 0.95), (0.0, 0.0, 1.0)),
            # Sibling native detail_glass_red on its own bottom-left UV patch (like NIS_GTR_12 tails)
            carbin.Vertex((0.8, 0.0, 2.0), (0.05, 0.55), (0.05, 0.55), (0.0, 0.0, 1.0)),
            carbin.Vertex((1.0, 0.0, 2.0), (0.45, 0.55), (0.45, 0.55), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.8, 0.2, 2.0), (0.05, 0.95), (0.05, 0.95), (0.0, 0.0, 1.0)),
        ]
        sub_fb = carbin.SubSection("detail_glass_red", 1, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2])
        sub_bg = carbin.SubSection("fogred", 1, 4, (0.0, 1.0, 0.0, 1.0), [3, 4, 5])
        sub_nat = carbin.SubSection("detail_glass_red", 1, 4, (0.0, 1.0, 0.0, 1.0), [6, 7, 8])
        sec = carbin.Section(
            "bumperRa",
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            lod_vertices=verts,
            subsections=[sub_fb, sub_bg, sub_nat],
        )

        t = dm.Texturing(Path(), size=(64, 64), native_optics=True, bake_lenses=True, gloss_enabled=False)
        t.atlases = _Atlases()
        t.families = (fm.LIGHTS, fm.LIGHTS_RAW)
        t.weights = {fm.LIGHTS: 1.0, fm.LIGHTS_RAW: 1.0}
        t._plan_body = [sec]
        t._plan_lods = {1}
        m_fb = fm.SubMaterial(
            role=fm.TEXTURED,
            technique="detail_glass_red",
            family=fm.LIGHTS_RAW,
            kind="textured",
            uv_transform=(0.0, 1.0, 0.0, 1.0),
            bounds=(0.0, 0.0, 1.0, 1.0),
        )
        m_nat = fm.SubMaterial(
            role=fm.TEXTURED,
            technique="detail_glass_red",
            family=fm.LIGHTS_RAW,
            kind="textured",
            uv_transform=(0.0, 1.0, 0.0, 1.0),
            bounds=(0.0, 0.0, 1.0, 1.0),
        )
        t.resolved[(id(sec), id(sub_fb))] = m_fb
        t.resolved[(id(sec), id(sub_nat))] = m_nat
        t.planned[id(sub_fb)] = (sub_fb, m_fb)
        t.planned[id(sub_nat)] = (sub_nat, m_nat)
        t.optics_mul_specs = [
            ls.LensMulSpec(
                scale=(1.0, 1.0, 1.0),
                bias=(0.0, 0.0, 0.0),
                direct=0.0,
                glancing=0.0,
                fresnel_scale=1.0,
                fresnel_power=1.0,
                fresnel_bias_a=0.0,
            )
        ]
        t.optics_mul_map = {id(sub_fb): 0, id(sub_nat): 0}
        t.optics_sub_info = {id(sub_fb): (sec.name, sub_fb.material), id(sub_nat): (sec.name, sub_nat.material)}
        t.atlas_subs = {id(sub_fb), id(sub_nat)}
        tri_uv_fb = [(0.05, 0.05), (0.45, 0.05), (0.05, 0.45)]
        tri_uv_nat = [(0.05, 0.55), (0.45, 0.55), (0.05, 0.95)]
        t.native_lens_tris = [
            (1, [verts[0].position, verts[1].position, verts[2].position], tri_uv_fb, 0, id(sub_fb)),
            (1, [verts[6].position, verts[7].position, verts[8].position], tri_uv_nat, 0, id(sub_nat)),
        ]
        tris = {fm.LIGHTS: [], fm.LIGHTS_RAW: [tri_uv_fb, tri_uv_nat]}
        keys = {fm.LIGHTS: [], fm.LIGHTS_RAW: [(id(sub_fb), 0), (id(sub_nat), 0)]}
        tested = {fm.LIGHTS: [], fm.LIGHTS_RAW: [False, False]}
        t._layout(tris, keys, tested, [], None)
        t._plan_layout_state = (tris, keys, tested, [], None)

        t.drop_native_optics({id(sub_fb)})
        self.assertEqual(t.submaterial(sec, sub_fb).family, fm.LIGHTS)
        self.assertEqual(t.material(sec, sub_fb), dm.LIGHTS_MAT)
        self.assertEqual(t.submaterial(sec, sub_nat).family, fm.LIGHTS_RAW)
        self.assertEqual(len(t.lamp_tris), 1)
        self.assertTrue(len(t.regions[fm.LIGHTS]) > 0)
        atlas = np.frombuffer(bytes(t.render()), np.uint8).reshape(64, 64, 4)
        r = t.regions[fm.LIGHTS][0]
        block = atlas[r.dst[1] : r.dst[1] + r.size[1], r.dst[0] : r.dst[0] + r.size[0]]
        self.assertGreater(float(block[..., 3].mean()), 0.0)

    def test_top_left_fill_rule_4x4_quad_both_rasterizers(self) -> None:
        """P2: Shared diagonal edge of a 4x4 quad emits exactly 16 fragments (zero double-counting)."""
        from dsfforza.convert import dsf_materials as dm

        sx = np.array([[0.0, 0.0, 4.0], [0.0, 4.0, 4.0]])
        sy = np.array([[0.0, 4.0, 4.0], [0.0, 4.0, 0.0]])
        sw = np.ones((2, 3))
        k, _, _ = cr._fragments(sx, sy, sw, 4, 4, top_left=True)
        self.assertEqual(len(k), 16)
        self.assertEqual(len(np.unique(k)), 16)

        step = dm.VISIBLE_STEP
        pos = np.array(
            [
                [[0.0, 0.0, 1.0], [4 * step, 0.0, 1.0], [4 * step, 4 * step, 1.0]],
                [[0.0, 0.0, 1.0], [4 * step, 4 * step, 1.0], [0.0, 4 * step, 1.0]],
            ]
        )
        s, _, _, _ = dm._zbuffer_fragments(pos, np.zeros((2, 3, 2)), 0.0, 0.0, 4, 4, cull_sign=1)
        self.assertEqual(len(s), 16)
        self.assertEqual(len(np.unique(s)), 16)

    def test_car_render_optics_culling_uses_projected_winding(self) -> None:
        """P2: Optics D3DCULL_CW culls by screen-space projected winding even if vertex normals face camera."""
        # Two optics triangles at z=0 facing camera at +z; tri 0 is CCW (front), tri 1 is CW (back),
        # while BOTH carry vertex normals pointing toward the camera (+z).
        pos = np.array(
            [
                [[-0.5, -0.5, 0.0], [0.5, -0.5, 0.0], [0.0, 0.5, 0.0]],  # CCW in world -> area < 0 in Y-down
                [[-0.5, -0.5, 0.0], [0.0, 0.5, 0.0], [0.5, -0.5, 0.0]],  # CW in world -> area > 0 (culled!)
            ],
            dtype=np.float32,
        )
        nrm = np.tile(np.array([0.0, 0.0, 1.0], np.float32), (2, 3, 1))
        uv = np.zeros((2, 3, 2), np.float32)
        ao = np.ones((2, 3), np.float32)
        opt = cr.Optics("mul", scale=(0.5, 0.5, 0.5), bias=(0.0, 0.0, 0.0))
        tex = np.full((2, 2, 4), 255, np.uint8)
        mat = cr.Material("optics_mul", tex, np.ones(3, np.float32), optics=opt)
        scene = cr.Scene(
            pos,
            nrm,
            uv,
            ao,
            np.array([0, 0], np.int32),
            [mat],
            trans_order=np.array([0, 0], np.int32),
        )
        cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 2.0), look=(0.0, 0.0, -1.0), fov=60.0)
        frame = cr.rasterize(scene, cr._View(scene, cam, 32, 32))
        emitted_tris = set()
        for _, gtri in frame.layers:
            emitted_tris.update(gtri.tolist())
        self.assertEqual(emitted_tris, {0})

    def test_fallback_bake_preserves_scrambled_shared_texels_with_skip_ids(self) -> None:
        """P1: lenses.bake(..., skip_ids=...) preserves raw alpha on texels shared with a skipped native lens."""
        from dsfforza.convert import lenses

        # 8x8 LIGHTS atlas: fallback lens has raw alpha=218; opaque backing has alpha=0.
        arr = np.zeros((8, 8, 4), dtype=np.uint8)
        arr[:, :4] = [180, 180, 180, 218]
        arr[:, 4:] = [20, 20, 20, 0]
        lights_buf = bytearray(arr.tobytes())

        class _Atlases:
            def get(self, _fam):
                return (8, 8, lights_buf)

        # Fallback lens covers [0..0.45] at z=2.0; skipped native lens shares [0..0.2] far away at x=0.8.
        verts = [
            carbin.Vertex((0.0, 0.0, 2.0), (0.05, 0.05), (0.05, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.2, 0.0, 2.0), (0.45, 0.05), (0.45, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.2, 2.0), (0.05, 0.45), (0.05, 0.45), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.05, -0.05, 1.98), (0.55, 0.05), (0.55, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.3, -0.05, 1.98), (0.95, 0.05), (0.95, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((-0.05, 0.3, 1.98), (0.55, 0.95), (0.55, 0.95), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.8, 0.0, 2.0), (0.05, 0.05), (0.05, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((1.0, 0.0, 2.0), (0.20, 0.05), (0.20, 0.05), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.8, 0.2, 2.0), (0.05, 0.20), (0.05, 0.20), (0.0, 0.0, 1.0)),
        ]
        sub_fb = carbin.SubSection("detail_glass_clear", 1, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2])
        sub_bg = carbin.SubSection("textured_reflector", 1, 4, (0.0, 1.0, 0.0, 1.0), [3, 4, 5])
        sub_nat = carbin.SubSection("detail_glass_clear", 1, 4, (0.0, 1.0, 0.0, 1.0), [6, 7, 8])
        sec = carbin.Section(
            "hooda",
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            lod_vertices=verts,
            subsections=[sub_fb, sub_bg, sub_nat],
        )
        lenses.bake([sec], {1}, _Atlases(), {id(sub_fb)}, Path(), skip_ids={id(sub_nat)})
        out = np.frombuffer(bytes(lights_buf), np.uint8).reshape(8, 8, 4)
        # Shared texel (0, 0) keeps raw alpha=218 (not wiped to 0 by dark backing); unshared texel (3, 0) bakes to 0.
        self.assertEqual(int(out[0, 0, 3]), 218)
        self.assertEqual(int(out[0, 3, 3]), 0)

    def test_lens_filter_map_passes_front_direction(self) -> None:
        """P2: _rear_lens_filter_map(front=True) filters front (-z) lenses, not rear (+z) lenses."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza_materials as fm

        raw = bytes([186, 186, 186, 255] * 4)

        class _Atlases:
            def get(self, _fam):
                return (2, 2, raw)

        t = dm.Texturing(Path(), native_optics=True)
        t.atlases = _Atlases()
        t.families = (fm.LIGHTS, fm.LIGHTS_RAW)
        t.optics_mul_specs = [
            ls.LensMulSpec(
                scale=(1.0, 1.0, 1.0),
                bias=(0.0, 0.0, 0.0),
                direct=0.0,
                glancing=0.0,
                fresnel_scale=1.0,
                fresnel_power=1.0,
                fresnel_bias_a=0.0,
            )
        ]
        # Front (-z) front-facing lens: z-negated area < 0 -> cull_sign=-1
        tri_front = [(0.0, 0.0, -2.0), (0.0, 0.1, -2.0), (0.1, 0.0, -2.0)]
        uvs = [(0.5, 0.5), (0.5, 0.5), (0.5, 0.5)]
        t.native_lens_tris = [(1, tri_front, uvs, 0, 200)]
        H, W = 32, 32
        hit = np.zeros((H, W), dtype=bool)
        hit[2, 2] = True
        depth_opaque = np.full((H, W), 1.5, dtype=np.float64)
        view = ((np.array([1]), np.array([1])), hit, (0.0, 0.0), dm.VISIBLE_STEP, depth_opaque)
        self.assertIsNone(t._rear_lens_filter_map(view, front=False, include_covers=False))
        got = t._rear_lens_filter_map(view, front=True, include_covers=False)
        self.assertIsNotNone(got)
        np.testing.assert_allclose(got[1, 1, 0], float(dm._pwl_lin_lut()[186]), atol=1e-6)

    def test_red_lamp_curve_native_projects_lens_texels_and_dedups_regions(self) -> None:
        """_red_lamp_curve_native pull-samples backing bulbs onto raw_only lens texels without double-counting."""
        from dsfforza.convert import forza_materials as fm

        sw, sh = 16, 16
        # Backing bulb region [0..8, 0..16]: bright red (255, 0, 0, 200).
        # Raw lens region [8..16, 0..16]: raw red swatch (200, 0, 0, 255).
        arr = np.zeros((sh, sw, 4), dtype=np.uint8)
        arr[:, :8] = [255, 0, 0, 200]
        arr[:, 8:] = [200, 0, 0, 255]
        raw_bytes = bytearray(arr.tobytes())

        class _Atlases:
            def get(self, _fam):
                return (sw, sh, raw_bytes)

        t = dm.Texturing(Path(), native_optics=True)
        t.atlases = _Atlases()
        t.families = (fm.LIGHTS, fm.LIGHTS_RAW)
        # Rear backing bulb quad at z=1.9, UV [0..0.5, 0..1]; front-facing lens quad at z=2.0, UV [0.5..1.0, 0..1]
        verts = [
            carbin.Vertex((0.0, 0.0, 1.9), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.2, 0.0, 1.9), (0.5, 0.0), (0.5, 0.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.2, 0.2, 1.9), (0.5, 1.0), (0.5, 1.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.2, 1.9), (0.0, 1.0), (0.0, 1.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.0, 2.0), (0.5, 0.0), (0.5, 0.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.2, 0.0, 2.0), (1.0, 0.0), (1.0, 0.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.2, 0.2, 2.0), (1.0, 1.0), (1.0, 1.0), (0.0, 0.0, 1.0)),
            carbin.Vertex((0.0, 0.2, 2.0), (0.5, 1.0), (0.5, 1.0), (0.0, 0.0, 1.0)),
        ]
        sub_bg = carbin.SubSection("textured_reflector", 1, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2, 0, 2, 3])
        sub_lens = carbin.SubSection("detail_glass_red", 1, 4, (0.0, 1.0, 0.0, 1.0), [4, 5, 6, 4, 6, 7])
        sec = carbin.Section(
            "body",
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            lod_vertices=verts,
            subsections=[sub_bg, sub_lens],
        )
        t._plan_body = [sec]
        t._plan_lods = {1}
        t.optics_mul_map = {id(sub_lens): 0}
        t.resolved[(id(sec), id(sub_bg))] = fm.SubMaterial(
            "textured_reflector", "lights", fm.LIGHTS, "textured", (1.0, 1.0, 0.0, 0.0), (0.0, 1.0, 0.0, 1.0)
        )
        t.resolved[(id(sec), id(sub_lens))] = fm.SubMaterial(
            "detail_glass_red", "lights", fm.LIGHTS_RAW, "textured", (1.0, 1.0, 0.0, 0.0), (0.0, 1.0, 0.0, 1.0)
        )
        t.lamp_tris = [
            (
                1,
                [verts[0].position, verts[1].position, verts[2].position],
                [verts[0].uv0, verts[1].uv0, verts[2].uv0],
                ("body", "textured_reflector"),
            ),
            (
                1,
                [verts[0].position, verts[2].position, verts[3].position],
                [verts[0].uv0, verts[2].uv0, verts[3].uv0],
                ("body", "textured_reflector"),
            ),
        ]
        t.optics_mul_specs = [
            ls.LensMulSpec(
                scale=(0.5, 0.0, 0.0),
                bias=(0.0, 0.0, 0.0),
                direct=0.0,
                glancing=0.0,
                fresnel_scale=1.0,
                fresnel_power=1.0,
                fresnel_bias_a=0.0,
            )
        ]
        t.native_lens_tris = [
            (
                1,
                [verts[4].position, verts[5].position, verts[6].position],
                [verts[4].uv0, verts[5].uv0, verts[6].uv0],
                0,
                id(sub_lens),
            ),
            (
                1,
                [verts[4].position, verts[6].position, verts[7].position],
                [verts[4].uv0, verts[6].uv0, verts[7].uv0],
                0,
                id(sub_lens),
            ),
        ]
        # Overlapping LIGHTS [0..16, 0..16] and LIGHTS_RAW [8..16, 0..16]: must deduplicate to <= 256 samples.
        t.regions = {
            fm.LIGHTS: [dm.Region(fm.LIGHTS, (0, 0, 16, 16))],
            fm.LIGHTS_RAW: [dm.Region(fm.LIGHTS_RAW, (8, 0, 16, 16))],
        }
        scores = t._red_lamp_curve_native(sw, sh, raw_bytes, t.regions[fm.LIGHTS])
        self.assertIsNotNone(scores)
        self.assertLessEqual(len(scores), sw * sh)
        # Backing bulb has score ~ (200/255)*1.0 = 0.784; projected lens texels are attenuated well below 0.5.
        self.assertGreater(sum(1 for s in scores if s < 0.5), 64)
        self.assertGreater(sum(1 for s in scores if s > 0.7), 64)
        # Re-merging LIGHTS + LIGHTS_RAW rects along MIN_GAP seams bridges L-shaped regions without merging distant ones.
        merged = dm._merge_region_boxes([(0, 0, 10, 10), (10, 0, 20, 10), (10, 10, 20, 20), (40, 0, 50, 10)])
        self.assertEqual(sorted(merged), [(0, 0, 20, 20), (40, 0, 50, 10)])

    def test_rear_glow_scale_defaults_and_xml_overrides(self) -> None:
        """rear_glow_scale separates Normal.xml sRGB defaults from .fxobj linear register defaults."""
        # Shared Normal.xml defaults (CPU sRGB->linear uploaded)
        self.assertAlmostEqual(
            ls.rear_glow_scale("tail_light", {}),
            ls._srgb_to_lin_scalar(2.0) / ls.DSF_BRAKE_RED_LIN,
            places=5,
        )
        self.assertAlmostEqual(
            ls.rear_glow_scale("lights_gls_taillightst", {}),
            1.0 / ls.DSF_RUN_RED_LIN,
            places=5,
        )
        # Compiled .fxobj shader-register defaults (absent from Normal.xml; already linear!)
        self.assertAlmostEqual(ls.rear_glow_scale("taillight2S", {}), 1.5 / ls.DSF_BRAKE_RED_LIN, places=5)
        self.assertAlmostEqual(ls.rear_glow_scale("taillightst", {}), 0.4 / ls.DSF_RUN_RED_LIN, places=5)
        # Per-car ShaderSettings.xml override IS linearised via sRGB->linear
        sc_rx7 = ls.rear_glow_scale("taillight2S", {"taillight2s": {"brakecolor": (1.75, 0.0, 0.0, 1.0)}})
        self.assertAlmostEqual(sc_rx7, ls._srgb_to_lin_scalar(1.75) / ls.DSF_BRAKE_RED_LIN, places=5)
        # Non-emitting, lens, and absent race-effect techniques return None
        for tech in (
            "textured_reflector",
            "reflector",
            "head_light",
            "lights_gls_noemit",
            "lights_gls_brinl",
            "detail_glass_red",
        ):
            self.assertIsNone(ls.rear_glow_scale(tech, {}))

    def test_dense_filter_map_and_mul_mask_cover_full_uv_without_polka_dots(self) -> None:
        """_rear_lens_filter_map and _native_mul_mask pull-sample 100% of covered UV texels and bound rims to 1px."""
        from dsfforza.convert import forza_materials as fm

        sw, sh = 64, 64
        # 64x64 atlas on a small 0.08m x 0.08m quad: 5mm grid has only ~16x16 = 256 hits vs 4,096 texels (6.25%).
        raw = bytes([186, 186, 186, 255] * (sw * sh))

        class _Atlases:
            def get(self, _fam):
                return (sw, sh, raw)

        t = dm.Texturing(Path(), native_optics=True)
        t.atlases = _Atlases()
        t.families = (fm.LIGHTS, fm.LIGHTS_RAW)
        t.optics_mul_specs = [
            ls.LensMulSpec(
                scale=(1.0, 1.0, 1.0),
                bias=(0.0, 0.0, 0.0),
                direct=0.0,
                glancing=0.0,
                fresnel_scale=1.0,
                fresnel_power=1.0,
                fresnel_bias_a=0.0,
            )
        ]
        # Rear (+z) backing quad at z=1.9, multiply lens at z=2.0
        p_bg = [(0.0, 0.0, 1.9), (0.08, 0.0, 1.9), (0.08, 0.08, 1.9), (0.0, 0.08, 1.9)]
        p_ln = [(0.0, 0.0, 2.0), (0.08, 0.0, 2.0), (0.08, 0.08, 2.0), (0.0, 0.08, 2.0)]
        uv_q = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
        t.lamp_tris = [
            (1, [p_bg[0], p_bg[1], p_bg[2]], [uv_q[0], uv_q[1], uv_q[2]], ("taillightL", "indicator_left")),
            (1, [p_bg[0], p_bg[2], p_bg[3]], [uv_q[0], uv_q[2], uv_q[3]], ("taillightL", "indicator_left")),
        ]
        t.native_lens_tris = [
            (1, [p_ln[0], p_ln[1], p_ln[2]], [uv_q[0], uv_q[1], uv_q[2]], 0, 10),
            (1, [p_ln[0], p_ln[2], p_ln[3]], [uv_q[0], uv_q[2], uv_q[3]], 0, 10),
        ]
        vd = t._lamp_view(front=False, grid=True, rear_half=True, with_depth=True)
        self.assertIsNotNone(vd)
        flt = t._rear_lens_filter_map(vd, front=False, include_covers=False)
        self.assertIsNotNone(flt)
        # Dense UV pull-sampling covers every single texel of the 64x64 quad (zero sparse polka-dot gaps)
        self.assertEqual(int(np.isfinite(flt[..., 0]).sum()), sw * sh)
        expected = float(dm._pwl_lin_lut()[186])
        np.testing.assert_allclose(flt[..., 0], expected, atol=1e-6)
        mul_mask = t._native_mul_mask()
        self.assertIsNotNone(mul_mask)
        self.assertEqual(int(mul_mask.sum()), sw * sh)

        # Rim bound check: occlude right half of the backing quad with an opaque blocker at z=1.95.
        # Occluded texels > 1 texel away from directly visible covered texels must remain NaN!
        p_occ = [(0.04, 0.0, 1.95), (0.08, 0.0, 1.95), (0.08, 0.08, 1.95), (0.04, 0.08, 1.95)]
        t.lamp_tris.extend(
            [
                (1, [p_occ[0], p_occ[1], p_occ[2]], [(0.0, 0.0), (0.01, 0.0), (0.01, 0.01)], ("body", "other")),
                (1, [p_occ[0], p_occ[2], p_occ[3]], [(0.0, 0.0), (0.01, 0.01), (0.0, 0.01)], ("body", "other")),
            ]
        )
        t.__dict__.pop("_lamp_views", None)
        vd2 = t._lamp_view(front=False, grid=True, rear_half=True, with_depth=True)
        flt2 = t._rear_lens_filter_map(vd2, front=False, include_covers=False)
        self.assertIsNotNone(flt2)
        self.assertTrue(np.isfinite(flt2[32, 10, 0]))
        self.assertTrue(np.isnan(flt2[32, 56, 0]))

    def test_native_rear_lamp_glow_fh1_fm4_noemit_raw_mask_and_front_rear_isolation(self) -> None:
        """_native_rear_lamp_glow reads unmodified raw alpha, splits conflicting UVs, and isolates front/rear."""
        import tempfile

        from dsfforza.convert import forza_materials as fm

        sw, sh = 16, 16
        # Raw Forza Lights.xds has A=200; simulate lenses.bake() modifying fm.LIGHTS alpha to 140!
        arr_raw = np.zeros((sh, sw, 4), dtype=np.uint8)
        arr_raw[:, :] = [200, 10, 10, 200]
        arr_baked = np.zeros((sh, sw, 4), dtype=np.uint8)
        arr_baked[:, :] = [200, 10, 10, 140]
        baked_bytes = bytearray(arr_baked.tobytes())

        class _Atlases:
            def get(self, _fam):
                return (sw, sh, baked_bytes)

        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td)
            (cdir / "ShaderSettings.xml").write_text(
                '<ShaderSettings><taillight2S><BrakeColor r="1.0" g="0.0" b="0.0" a="1.0"/></taillight2S></ShaderSettings>',
                encoding="utf-8",
            )
            t = dm.Texturing(cdir, native_optics=True)
            t.atlases = _Atlases()
            t.families = (fm.LIGHTS, fm.LIGHTS_RAW, fm.LIGHTS_REAR)
            t._raw_lights_rgba = bytes(arr_raw.tobytes())
            uvs = np.array(
                [
                    [[0.0, 0.0], [0.5, 0.0], [0.5, 1.0]],  # taillight2S on fm.LIGHTS (emitting)
                    [[0.0, 0.0], [0.5, 1.0], [0.0, 1.0]],
                    [[0.5, 0.0], [0.75, 0.0], [0.75, 1.0]],  # lights_gls_noemit (zeroed)
                    [[0.5, 0.0], [0.75, 1.0], [0.5, 1.0]],
                    [[0.75, 0.0], [1.0, 0.0], [1.0, 1.0]],  # detail_glass_red fallback (left NaN)
                    [[0.75, 0.0], [1.0, 1.0], [0.75, 1.0]],
                    [[0.0, 0.0], [0.25, 0.0], [0.25, 1.0]],  # conflicting rear tail_light split to fm.LIGHTS_REAR
                    [[0.0, 0.0], [0.25, 1.0], [0.0, 1.0]],
                ],
                dtype=np.float64,
            )
            t.rear_lamps = (uvs, np.zeros(8, dtype=int), np.zeros(8, dtype=bool))
            t._rear_lamp_techniques = [
                "taillight2S",
                "taillight2S",
                "lights_gls_noemit",
                "lights_gls_noemit",
                "detail_glass_red",
                "detail_glass_red",
                "tail_light",
                "tail_light",
            ]
            t._rear_lamp_families = [
                fm.LIGHTS,
                fm.LIGHTS,
                fm.LIGHTS,
                fm.LIGHTS,
                fm.LIGHTS,
                fm.LIGHTS,
                fm.LIGHTS_REAR,
                fm.LIGHTS_REAR,
            ]
            # Mark [0..4] as front-owned UV texels: fm.LIGHTS rear glow must NOT leak into front [0..4],
            # while fm.LIGHTS_REAR keeps its own full derived glow [0..4] isolated from front day_glow!
            front_uv = np.zeros((sh, sw), dtype=bool)
            front_uv[:, :4] = True
            t._front_lights_uv = front_uv

            rear_main, rear_splits = t._native_rear_lamp_glow(arr_baked)
            self.assertIsNotNone(rear_main)
            self.assertIn(fm.LIGHTS_REAR, rear_splits)
            rear_split = rear_splits[fm.LIGHTS_REAR]
            # Uses unmodified raw A=200 (NOT baked A=140!)
            expected_fh1 = (1.0 / ls.DSF_BRAKE_RED_LIN) * (200.0 / 255.0) * 255.0
            np.testing.assert_allclose(rear_main[8, 6], expected_fh1, atol=1e-4)
            self.assertEqual(float(rear_main[8, 10]), 0.0)
            self.assertTrue(np.isnan(rear_main[8, 14]))
            # Front-owned UV column x=2 is excluded from rear_main (no rear->front leak)...
            self.assertTrue(np.isnan(rear_main[8, 2]))
            # ...while the split conflicting rear tail_light gets full derived glow on fm.LIGHTS_REAR!
            self.assertAlmostEqual(float(rear_split[8, 2]), 255.0, places=4)

            # Verify _glow_parts does NOT divide pre-lens rear glow by f_red a second time behind a 50% cover!
            p_bg = [(0.0, 0.0, 1.9), (0.2, 0.0, 1.9), (0.2, 0.2, 1.9), (0.0, 0.2, 1.9)]
            p_cov = [(0.0, 0.0, 2.0), (0.2, 0.0, 2.0), (0.2, 0.2, 2.0), (0.0, 0.2, 2.0)]
            uv_q = [(0.0, 0.0), (0.5, 0.0), (0.5, 1.0), (0.0, 1.0)]
            t.lamp_tris = [
                (1, [p_bg[0], p_bg[1], p_bg[2]], [uv_q[0], uv_q[1], uv_q[2]], ("taillightL", "taillight2S")),
                (1, [p_bg[0], p_bg[2], p_bg[3]], [uv_q[0], uv_q[2], uv_q[3]], ("taillightL", "taillight2S")),
            ]
            t.optics_cov_specs = [
                ls.CoverSpec(
                    is_textured=False,
                    glass_rgb_lin=(0.0, 0.0, 0.0),
                    glass_w=0.5,
                    paint_scale=1.0,
                    max_opacity=1.0,
                    f0=0.0,
                    fresnel_scalar=0.0,
                    spec_power=50.0,
                    spec_amount=0.0,
                )
            ]
            t.native_cover_tris = [
                (1, [p_cov[0], p_cov[1], p_cov[2]], [uv_q[0], uv_q[1], uv_q[2]], 0, 20),
                (1, [p_cov[0], p_cov[2], p_cov[3]], [uv_q[0], uv_q[2], uv_q[3]], 0, 20),
            ]
            _, rear_parts = t._glow_parts()
            self.assertIsNotNone(rear_parts)
            np.testing.assert_allclose(rear_parts[8, 6], expected_fh1, atol=1e-4)
            # Front-owned x=2 also stays NaN in _glow_parts even under cover (no unranked rear->front leak!)
            self.assertTrue(np.isnan(rear_parts[8, 2]))

            # FM4 path: uses PWLGammaToLinear(R), ignoring A (even when A=0!)
            fm4_dir = cdir / "fm4" / "TEST_CAR_11"
            fm4_dir.mkdir(parents=True)
            t_fm4 = dm.Texturing(fm4_dir, native_optics=True)
            t_fm4.atlases = _Atlases()
            t_fm4.families = (fm.LIGHTS, fm.LIGHTS_RAW)
            arr_fm4 = np.zeros((sh, sw, 4), dtype=np.uint8)
            arr_fm4[:, :8] = [186, 10, 10, 0]  # R=186, A=0 -> FM4 must still glow from PWL(186)
            t_fm4.rear_lamps = (uvs[:2], np.zeros(2, dtype=int), np.zeros(2, dtype=bool))
            t_fm4._rear_lamp_techniques = ["tail_light", "tail_light"]
            glow_fm4, _ = t_fm4._native_rear_lamp_glow(arr_fm4)
            self.assertIsNotNone(glow_fm4)
            expected_fm4 = (
                min(1.0, (ls._srgb_to_lin_scalar(2.0) / ls.DSF_BRAKE_RED_LIN) * float(dm._pwl_lin_lut()[186])) * 255.0
            )
            np.testing.assert_allclose(glow_fm4[8, 4], expected_fm4, atol=1e-4)

    def test_rear_bucket_scale_separation_per_family_mul_mask_and_plane_z(self) -> None:
        """Incompatible rear emitter scales split cleanly, mul_mask stays per family, and small tris project."""
        from dsfforza.convert import forza_materials as fm

        sw, sh = 16, 16
        raw = bytes([186, 186, 186, 255] * (sw * sh))

        class _Atlases:
            def get(self, _fam):
                return (sw, sh, raw)

        # Incompatible scales sharing UVs split into separate buckets; identical scales share one bucket.
        ex_ov = np.array([1, 2, 3], dtype=np.int64)
        ey_ov = np.array([1, 1, 1], dtype=np.int64)
        assigned = dm.Texturing._assign_rear_buckets(
            [
                ("bumperRa", "taillight2S", ex_ov, ey_ov),
                ("bumperRa", "taillightst", ex_ov, ey_ov),
                ("taillightR", "taillight2S", ex_ov, ey_ov),
            ],
            np.zeros((sh, sw), dtype=bool),
            {},
            sh,
            sw,
        )
        self.assertNotIn(("bumperRa", "taillight2S"), assigned)
        self.assertNotIn(("taillightR", "taillight2S"), assigned)
        self.assertEqual(assigned[("bumperRa", "taillightst")], fm.LIGHTS_REAR)

        # Per-family _native_mul_mask isolates RGB coverage across fm.LIGHTS vs fm.LIGHTS_REAR.
        t_cov = dm.Texturing(Path(), native_optics=True)
        t_cov.atlases = _Atlases()
        t_cov.families = (fm.LIGHTS, fm.LIGHTS_RAW, fm.LIGHTS_REAR)
        t_cov.optics_mul_specs = [
            ls.LensMulSpec(
                scale=(1.0, 1.0, 1.0),
                bias=(0.0, 0.0, 0.0),
                direct=0.0,
                glancing=0.0,
                fresnel_scale=1.0,
                fresnel_power=1.0,
                fresnel_bias_a=0.0,
            )
        ]
        pa = [(0.0, 0.0, 1.9), (0.05, 0.0, 1.9), (0.05, 0.05, 1.9), (0.0, 0.05, 1.9)]
        pb = [(0.10, 0.0, 1.9), (0.15, 0.0, 1.9), (0.15, 0.05, 1.9), (0.10, 0.05, 1.9)]
        pl = [(0.0, 0.0, 2.0), (0.05, 0.0, 2.0), (0.05, 0.05, 2.0), (0.0, 0.05, 2.0)]
        uv_sh = [(0.0, 0.0), (0.5, 0.0), (0.5, 1.0), (0.0, 1.0)]
        t_cov.lamp_tris = [
            (1, [pa[0], pa[1], pa[2]], [uv_sh[0], uv_sh[1], uv_sh[2]], ("trunk", "tail_light"), fm.LIGHTS_REAR),
            (1, [pa[0], pa[2], pa[3]], [uv_sh[0], uv_sh[2], uv_sh[3]], ("trunk", "tail_light"), fm.LIGHTS_REAR),
            (1, [pb[0], pb[1], pb[2]], [uv_sh[0], uv_sh[1], uv_sh[2]], ("bumperRa", "reverse_light"), fm.LIGHTS),
            (1, [pb[0], pb[2], pb[3]], [uv_sh[0], uv_sh[2], uv_sh[3]], ("bumperRa", "reverse_light"), fm.LIGHTS),
        ]
        t_cov.native_lens_tris = [
            (1, [pl[0], pl[1], pl[2]], [uv_sh[0], uv_sh[1], uv_sh[2]], 0, 99),
            (1, [pl[0], pl[2], pl[3]], [uv_sh[0], uv_sh[2], uv_sh[3]], 0, 99),
        ]
        m_rear = t_cov._native_mul_mask(fm.LIGHTS_REAR)
        self.assertIsNotNone(m_rear)
        self.assertTrue(bool(m_rear[8, 4]))
        self.assertIsNone(t_cov._native_mul_mask(fm.LIGHTS))

        # Small triangles (area ~ 5e-7 m^2 >> 1e-9 * step^2) use plane-z projection, not texel depth.
        small_tri = np.array([[[0.0, 0.0, 1.0], [1e-3, 0.0, 1.002], [0.0, 5e-4, 1.0]]], dtype=np.float64)
        z_proj = dm.Texturing._cell_plane_z(
            small_tri,
            np.array([0]),
            np.array([[2e-4, 1e-4, 1.0004]]),
            np.array([8e-4]),
            np.array([1e-4]),
            dm.VISIBLE_STEP,
        )
        np.testing.assert_allclose(z_proj[0], 1.0016, atol=1e-7)


class TestLampOpticsReflAndDamage(unittest.TestCase):
    """Tests for Fix 1 (sqrt-RT pass-1 squaring, LDR clamp, no g_fTexMul2.z) and Fix 2
    (stride-32 GPVD, s12 crush + normal delta, s9.byte2 optics binding, broken-lamp UV1)."""

    def test_gpvd_gppm_and_marps_match_vanilla_stride32_lights_lod1(self) -> None:
        # Exact 5-element stride-32 GPVD matching vanilla Lights_LOD1 GPCH 173 (0xa7ca67ec)
        n_el = struct.unpack_from("<I", ls.GPVD_STANDARD, 0)[0]
        self.assertEqual(n_el, 5)
        elems = [struct.unpack_from("<4I", ls.GPVD_STANDARD, 4 + 16 * i) for i in range(n_el)]
        self.assertEqual(
            elems,
            [
                (0, 4, 1, 0x1C27938A),  # POSITION
                (8, 4, 8, 0xD1E1A9A5),  # TEXCOORD0 (UV0 + UV1)
                (9, 4, 2, 0x7C473A57),  # TEXCOORD1 (s9)
                (5, 4, 6, 0xC0384D2E),  # NORMAL (s5)
                (12, 4, 8, 0x90DEEC72),  # TEXCOORD4 (s12 vec3DamagePos)
            ],
        )

        # Every custom GPCH GPPM declares g_v4PerPanelData, g_v4LightColours, g_texDecalNormalMap,
        # and drops unused g_fTexMul2 from FORZA_LensReflect / FORZA_LampCover.
        for name, (_, gpch) in ls.build_gpch_entries().items():
            gppm = gpch.children[2].payload
            count = struct.unpack_from("<4I", gppm, 0)[2]
            names = {
                gppm[16 + i * 64 + 36 : 16 + i * 64 + 64].split(b"\0", 1)[0].decode("latin-1") for i in range(count)
            }
            self.assertIn("g_v4PerPanelData", names, name)
            self.assertIn("g_v4LightColours", names, name)
            self.assertIn("g_fDamageEnabled", names, name)
            self.assertIn("g_samDecalNormalMap", names, name)
            self.assertIn("g_texDecalNormalMap", names, name)
            self.assertNotIn("g_fTexMul2", names, name)

        # Every MARP list binds g_texDecalNormalMap -> 00122b6db3fa1227
        spec_mul = ls.lens_mul_spec("detail_glass_red", {})
        spec_cov = ls.cover_spec("glass", {})
        for label, marps in (
            ("mul", ls.make_mul_marps(spec_mul, b"\x01" * 8)),
            ("refl_full", ls.make_refl_marps(spec_mul, lod1=False)),
            ("refl_lod1", ls.make_refl_marps(spec_mul, lod1=True)),
            ("cover_full", ls.make_cover_marps(spec_cov, b"\x01" * 8, lod1=False)),
            ("cover_lod1", ls.make_cover_marps(spec_cov, b"\x01" * 8, lod1=True)),
        ):
            texs = {
                m[:32].split(b"\0", 1)[0].decode("latin-1"): m[32:40]
                for m in marps
                if struct.unpack_from("<I", m, 48)[0] == 9
            }
            self.assertEqual(texs.get("g_texDecalNormalMap"), ls.SHARED_DECAL_NORMAL_UID, label)

    def test_car_render_optics_refl_squares_ldr_env_and_cover_clamps_hdr_env(self) -> None:
        # FORZA_LensReflect: (saturate(env) * k)^2 * shadowMod (matches Forza sqrt-RT pass 1)
        m_refl = cr.Material(
            "optics_refl",
            None,
            np.ones(3, np.float32),
            optics=cr.Optics("refl", direct=0.1, glancing=0.4, fresnel_scale=1.0, fresnel_power=5.0),
        )
        n = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0]], np.float32)
        # Facing (ndv=1 -> k=0.1) and grazing (ndv=0 -> k=0.4)
        ray = np.array([[0.0, 0.0, -1.0], [1.0, 0.0, 0.0]], np.float32)
        occ = np.array([1.0, 1.0], np.float32)
        # Extreme HDR env=10.0 must clamp to 1.0 so facing = 0.1^2 = 0.01, grazing = 0.4^2 = 0.16
        hdr_lt = cr.Lighting(key=0.0, ambient=0.0, env=10.0)
        with mock.patch.object(cr, "_environment", return_value=np.ones((2, 3), np.float32)):
            out_r = cr._shade_optics_refl(m_refl, n, ray, occ, hdr_lt)
        np.testing.assert_allclose(out_r[0], 0.01, atol=1e-5)
        np.testing.assert_allclose(out_r[1], 0.16, atol=1e-5)

        # FORZA_LampCover: envLit = saturate(env) * lit (HDR env=10.0 clamps to 1.0)
        m_cov = cr.Material(
            "optics_cover",
            None,
            np.ones(3, np.float32),
            optics=cr.Optics(
                "cover",
                is_textured=False,
                glass_color=(0.0, 0.0, 0.0, 0.3),
                max_opacity=1.0,
                f0=1.0,
                fresnel_scalar=1.0,  # Fr = 1.0 -> coverRgb = envLit, a = 1.0 -> add = 1.0 * envLit
                spec_intensity=0.0,
            ),
        )
        light = np.array([0.0, 0.0, 1.0], np.float32)
        uv = np.zeros((2, 2), np.float32)
        with mock.patch.object(cr, "_environment", return_value=np.ones((2, 3), np.float32)):
            add_c, _ = cr._shade_optics_cover(m_cov, light, n, uv, ray, occ, hdr_lt)
        np.testing.assert_allclose(add_c, 1.0, atol=1e-5)

    def test_bind_native_optics_propagates_s9_without_altering_lamps(self) -> None:
        sec = TestLampPlanNativeFallback._make_section(
            "taillightL",
            [
                ("tail_light", 1, (0.6, 0.5, 2.0)),  # backing bulb (Forza +z -> DSF -z rear)
                ("detail_glass_red", 1, (0.6, 0.5, 2.05)),  # lens right in front (rearward) of bulb
                ("glass", 1, (0.6, 0.5, 2.08)),  # cover over lens
                ("detail_glass_clear", 1, (-0.6, 0.5, 2.05)),  # opposite-side orphan lens, no backing lamp
            ],
        )

        class _Place:
            def point(self, p):
                return (p[0], p[1], -p[2])

            def normal(self, n):
                return (n[0], n[1], -n[2])

        sub_bulb, sub_lens, sub_cov, sub_orphan = sec.subsections
        native = frozenset({id(sub_lens), id(sub_cov), id(sub_orphan)})
        plan = lights.LampPlan.build([sec], _Place(), 0.0, native_lenses=native, drawn_lods=frozenset({1}))
        # Assign a synthetic light_id = 4 to the single rear tail lamp
        self.assertEqual(len(plan.lamps), 1)
        lamp = next(iter(plan.lamps.values()))
        lamp.light_id = 4
        before_lamps = dict(plan.lamps)
        before_tri_lamp = dict(plan.tri_lamp)
        before_report = plan.report()

        plan.bind_native_optics([sec], _Place(), 0.0, native)

        # Zero regressions in LampPlan lamps, tri_lamp, or report
        self.assertEqual(plan.lamps, before_lamps)
        self.assertEqual(plan.tri_lamp, before_tri_lamp)
        self.assertEqual(plan.report(), before_report)
        self.assertIsNone(plan.rear_tail_lamp(sub_lens, 0))
        self.assertIsNone(plan.rear_tail_lamp(sub_cov, 0))

        # Lens and cover behind the bulb get lightId + 1 = 5; orphan stays 0
        self.assertEqual(plan.light_byte(sub_bulb, 0), 5)
        self.assertEqual(plan.light_byte(sub_lens, 0), 5)
        self.assertEqual(plan.light_byte(sub_cov, 0), 5)
        self.assertEqual(plan.light_byte(sub_orphan, 0), 0)
        self.assertEqual(plan.sub_light_map(sub_lens), {0: 5})
        self.assertEqual(plan.sub_light_map(sub_cov), {0: 5})
        self.assertIsNone(plan.sub_light_map(sub_orphan))

    def test_damage_plan_uv1_routes_optics_s9_to_local_broken_lamp_tile(self) -> None:
        """Stride-32 optics vertices with s9.byte2 > 0 query host local (broken-lamp) UV1;
        s9.byte2 == 0 falls back to paint UV1, and s12 crush target is written to both."""
        from dsfforza.convert import forza2dsf
        from dsfforza.convert.damage.core import Box, Grid
        from dsfforza.convert.damage.host import HostField
        from dsfforza.convert.damage.plan import DamageOptions, DamagePlan
        from dsfforza.convert.damage.uv import Uv1Field

        host_lights_mat = b"\xaa" * 8
        paint_mat = forza2dsf.PAINT
        optics_mat = b"\xfe\x12\x00\x01\x02\x03\x04\x2d"  # custom optics UID (not in SHARED)

        # Build minimal HostField with one host Lights triangle (local=True, UV1=(0.64, 0.35))
        # and one shared paint triangle (local=False, UV1=(0.98, 0.01)).
        tri_pts = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        uvf = Uv1Field(
            [
                (tri_pts, [(0.64, 0.35), (0.64, 0.35), (0.64, 0.35)], (0, 0), host_lights_mat, True, (0.0, 0.0, 1.0)),
                (tri_pts, [(0.98, 0.01), (0.98, 0.01), (0.98, 0.01)], (0, 0), paint_mat, False, (0.0, 0.0, 1.0)),
            ],
            Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)),
        )
        f = HostField(
            points=[(0.0, 0.0, 0.0)],
            disp=[(0.0, 0.0, -0.2)],
            pairs=[(0, 0)],
            box=Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)),
            by_pair={(0, 0): Grid([(0.0, 0.0, 0.0)], [0])},
            all_grid=Grid([(0.0, 0.0, 0.0)], [0]),
            uv1=uvf,
            local={host_lights_mat},
        )
        dp = object.__new__(DamagePlan)
        dp.f2d = forza2dsf
        dp.opts = DamageOptions()
        dp.forza_box = Box((-1.0, -1.0, -1.0), (1.0, 1.0, 1.0))
        dp.panels = {}
        dp.swings = set()
        dp.mirror = {}
        dp._seam = {}
        dp._seam_rep = {}
        dp._seam_written = set()
        dp._pin = {}
        dp.exposed_boxes = {}
        dp.report = {}
        dp.bound = lambda pair: pair
        dp._rigid = lambda _pair: False
        dp._pin_weight = lambda _pair, _p: 1.0

        self.assertTrue(dp._is_local(f, optics_mat))

        # Two stride-32 optics vertices: v0 has s9.byte2=5 (lamp), v1 has s9.byte2=0 (no lamp)
        def make_v32(x: float, y: float, light_b: int) -> bytes:
            b = bytearray(32)
            struct.pack_into("<4h", b, 0, round(x * 4096), round(y * 4096), 0, 4096)
            struct.pack_into("<4B", b, 16, 0, 0, light_b, 1)
            struct.pack_into("<4B", b, 20, 128, 128, 128, 128)
            return bytes(b)

        builder = forza2dsf.Builder(b"\x01\x02\x03\x04", layout={optics_mat: (32, 7)})
        sub_lit = builder.add(
            optics_mat, [make_v32(0.0, 0.0, 5), make_v32(0.1, 0.0, 5), make_v32(0.0, 0.1, 5)], [(0, 1, 2)]
        )
        sub_unlit = builder.add(
            optics_mat, [make_v32(0.0, 0.0, 0), make_v32(0.1, 0.0, 0), make_v32(0.0, 0.1, 0)], [(0, 1, 2)]
        )
        dp._finish(builder, [sub_lit, sub_unlit], (0, 0), f)

        buf = builder.buffers[32]
        # v0 (lit optics) got host broken-lamp UV1 (0.64, 0.35) and s12.z = -0.2
        uv1_lit = struct.unpack_from("<2e", buf, 0 * 32 + 12)
        s12_lit = struct.unpack_from("<4e", buf, 0 * 32 + 24)
        self.assertAlmostEqual(uv1_lit[0], 0.64, places=2)
        self.assertAlmostEqual(uv1_lit[1], 0.35, places=2)
        self.assertAlmostEqual(s12_lit[2], -0.2, places=2)
        # v3 (unlit optics) got shared paint UV1 (0.98, 0.01) and s12.z = -0.2
        uv1_unlit = struct.unpack_from("<2e", buf, 3 * 32 + 12)
        s12_unlit = struct.unpack_from("<4e", buf, 3 * 32 + 24)
        self.assertAlmostEqual(uv1_unlit[0], 0.98, places=2)
        self.assertAlmostEqual(uv1_unlit[1], 0.01, places=2)
        self.assertAlmostEqual(s12_unlit[2], -0.2, places=2)

    def test_build_optics_maco_sets_per_pass_damage_enabled_flag(self) -> None:
        """P1 #1: build_optics_maco sets g_fDamageEnabled=0.0 on the 4 undamaged passes and 1.0 on the 2 damaged passes."""
        sample_marp = _leaf("MARP", ls.marp_float("dummy", 0.0))
        marcs = []
        for pass_hash in sorted(ls.COLOUR_PASSES):
            marh_data = bytearray(40)
            struct.pack_into("<I", marh_data, 0, pass_hash)
            marcs.append(_container("MARC", [_leaf("MARH", bytes(marh_data)), sample_marp]))
        # Also include a depth pass (non-colour)
        depth_marh = bytearray(40)
        struct.pack_into("<I", depth_marh, 0, 0xC41D2DA4)
        marcs.append(_container("MARC", [_leaf("MARH", bytes(depth_marh)), sample_marp]))
        template = _container("MACO", [_leaf("MAHE", b"\x00" * 16), _leaf("MATX", b"R:\\Glass.matxml\0"), *marcs])

        spec = ls.lens_mul_spec("detail_glass_red", {})
        maco = ls.build_optics_maco(
            io.BytesIO(),
            template,
            b"\x55" * 8,
            "FORZA_LensMultiply_0",
            ls.UID_LENS_MUL,
            ls.make_mul_marps(spec, b"\x01" * 8),
        )
        seen_passes: dict[int, float] = {}
        for marc in maco.children:
            if marc.tag != "MARC":
                continue
            ph = struct.unpack_from("<I", marc.children[0].payload, 0)[0]
            if ph not in ls.COLOUR_PASSES:
                continue
            floats = {
                p.payload[:32].split(b"\0", 1)[0].decode("latin-1"): struct.unpack_from("<f", p.payload, 32)[0]
                for p in marc.children[1:]
                if struct.unpack_from("<I", p.payload, 48)[0] == 1
            }
            self.assertIn("g_fDamageEnabled", floats, hex(ph))
            seen_passes[ph] = floats["g_fDamageEnabled"]

        self.assertEqual(set(seen_passes), ls.COLOUR_PASSES)
        for ph in ls.COLOUR_PASSES - ls.DAMAGED_COLOUR_PASSES:
            self.assertEqual(seen_passes[ph], 0.0, f"undamaged pass {ph:#x} must have g_fDamageEnabled=0.0")
        for ph in ls.DAMAGED_COLOUR_PASSES:
            self.assertEqual(seen_passes[ph], 1.0, f"damaged pass {ph:#x} must have g_fDamageEnabled=1.0")
        self.assertEqual(ls.DAMAGED_COLOUR_PASSES, frozenset({0x57937537, 0xAF357C52}))

    def test_v4_gpch_uids_upgrade_archive_with_v1_v2_and_v3_gpchs(self) -> None:
        """v4 GPCH UIDs (0xF024A034..0xF024A039 + shared lens UIDs) are distinct from retired v1/v2/v3 and append cleanly."""
        v1_uids = {struct.pack("<II", h, 100) for h in range(0xF024A001, 0xF024A006)}
        v2_cover_uids = {struct.pack("<II", h, 100) for h in (0xF024A014, 0xF024A015)}
        v3_cover_uids = {struct.pack("<II", h, 100) for h in (0xF024A024, 0xF024A025)}
        v4_uids = {
            struct.pack("<II", h, 100)
            for h in (
                0xF024A011,
                0xF024A012,
                0xF024A013,
                0xF024A034,
                0xF024A035,
                0xF024A036,
                0xF024A037,
                0xF024A038,
                0xF024A039,
            )
        }
        self.assertEqual(ls.ALL_GPCH_UIDS, v4_uids)
        self.assertTrue(ls.ALL_GPCH_UIDS.isdisjoint(v1_uids))
        self.assertTrue(ls.ALL_GPCH_UIDS.isdisjoint(v2_cover_uids))
        self.assertTrue(ls.ALL_GPCH_UIDS.isdisjoint(v3_cover_uids))

        # Seed a synthetic SSIC with retired v1/v2/v3 cover GPCH UIDs already present
        stream, ssic = _synthetic_ssic()
        mdxn = ssic.children[0]
        drsp0, drsp4 = mdxn.children[0], mdxn.children[4]
        retired = v1_uids | v2_cover_uids | v3_cover_uids
        for u in sorted(retired):
            drsp0.children.append(_container("GPCH", [_leaf("GPCI", u)]))
        mdid = drsp4.children[0]
        mdid.payload = mdid.payload + b"".join(sorted(retired))

        added = ls.inject_ssic_gpchs(stream, ssic)
        self.assertEqual(added, 9)
        gpci_all = {c.children[0].payload for c in drsp0.children if c.tag == "GPCH"}
        self.assertTrue(v4_uids.issubset(gpci_all))
        self.assertEqual(ls.inject_ssic_gpchs(stream, ssic), 0)

    def test_uv1_field_dedicated_lamp_pool_preserves_chassis_shared_and_unlit_lights(self) -> None:
        """P2 #1: General Uv1Field pool keeps vehicle-specific chassis, shared trims, and unlit Lights 100%
        untouched; lit lamp vertices (lamp=True) query the dedicated host lit-lamp UV1 pool."""
        from dsfforza.convert import forza2dsf
        from dsfforza.convert.damage.core import Box
        from dsfforza.convert.damage.uv import Uv1Field

        host_lights_mat = b"\xaa" * 8
        host_chassis_mat = b"\xbb" * 8
        shared_mirror_mat = b"\xcc" * 8
        paint_mat = forza2dsf.PAINT
        pts = [
            [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],  # 0: lit lamp tri (broken-lamp tile)
            [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],  # 1: unlit trim on Lights (clean texel)
            [[0.5, 0.0, 0.0], [1.5, 0.0, 0.0], [0.5, 1.0, 0.0]],  # 2: vehicle-specific chassis tri (host 197/198)
            [[0.5, 0.5, 0.0], [1.5, 0.5, 0.0], [0.5, 1.5, 0.0]],  # 3: shared mirror/prop tri
            [[0.2, 0.0, 0.0], [1.2, 0.0, 0.0], [0.2, 1.0, 0.0]],  # 4: shared paint tri
        ]
        meta = [
            # Host Lights submodel defined in interior (is_loc=False on ext), 1 lit + 1 unlit trim
            (
                [[[0.64, 0.35]] * 3, [[0.98, 0.01]] * 3],
                [(0, 0), (0, 0)],
                host_lights_mat,
                False,
                [True, False],
                [0.0, 0.0],
                [0.0, 0.0],
                [1.0, 1.0],
            ),
            # Vehicle-specific chassis (is_loc=True, lit_tri=[False])
            (
                [[[0.33, 0.44]] * 3],
                [(0, 0)],
                host_chassis_mat,
                True,
                [False],
                [0.0],
                [0.0],
                [1.0],
            ),
            # Shared mirror/prop (is_loc=False, lit_tri=[False])
            (
                [[[0.22, 0.88]] * 3],
                [(0, 0)],
                shared_mirror_mat,
                False,
                [False],
                [0.0],
                [0.0],
                [1.0],
            ),
            # Shared paint (lit_tri=None)
            (
                [[[0.10, 0.20]] * 3],
                [(0, 0)],
                paint_mat,
                False,
                None,
                [0.0],
                [0.0],
                [1.0],
            ),
        ]
        out_tris, lamp_tris = Uv1Field._build_uv1_tris(pts, meta)
        # All 5 triangles remain in the general pool untouched; only index 0 is in lamp_tris
        self.assertEqual(len(out_tris), 5)
        self.assertEqual(lamp_tris, {0})
        self.assertFalse(out_tris[0][4])  # is_loc unchanged!
        self.assertTrue(out_tris[2][4])  # chassis local flag preserved!

        box = Box((-2.0, -2.0, -2.0), (2.0, 2.0, 2.0))
        uvf = Uv1Field(out_tris, box, lamp_tris=lamp_tris)
        uvf_base = Uv1Field(out_tris, box)  # without lamp_tris

        # Every non-lamp query (chassis, shared mirror, unlit Lights, paint) matches baseline bit-for-bit
        for q, mat, is_loc in (
            ((0.6, 0.1, 0.0), host_chassis_mat, True),
            ((0.6, 0.6, 0.0), shared_mirror_mat, False),
            ((0.2, 0.1, 0.0), paint_mat, False),
            ((0.05, 0.05, 0.0), host_lights_mat, False),
        ):
            self.assertEqual(
                uvf.lookup(q, (0, 0), mat, is_loc, False, (0.0, 0.0, 1.0), None, lamp=False),
                uvf_base.lookup(q, (0, 0), mat, is_loc, False, (0.0, 0.0, 1.0), None, lamp=False),
            )
            self.assertEqual(
                uvf.lookup_many([(q, (0, 0), mat, is_loc, False, (0.0, 0.0, 1.0), None, False)]),
                uvf_base.lookup_many([(q, (0, 0), mat, is_loc, False, (0.0, 0.0, 1.0), None)]),
            )

        # Lit lamp query (lamp=True) hits the dedicated broken-lamp UV1 (0.64, 0.35) even when local=False
        # and even on an unrelated custom optics material UID!
        optics_uid = b"\xfe\x12\x00\x01\x02\x03\x04\x2d"
        hit_scalar = uvf.lookup((0.6, 0.1, 0.0), (0, 0), optics_uid, False, False, (0.0, 0.0, 1.0), None, lamp=True)
        hit_batch = uvf.lookup_many([((0.6, 0.1, 0.0), (0, 0), optics_uid, False, False, (0.0, 0.0, 1.0), None, True)])[
            0
        ]
        self.assertEqual(hit_scalar, hit_batch)
        self.assertAlmostEqual(hit_scalar[0][0], 0.64, places=5)
        self.assertAlmostEqual(hit_scalar[0][1], 0.35, places=5)

    def test_uv1_field_dedicated_lamp_pool_excludes_clean_lit_charts(self) -> None:
        """P2: Lit host triangles on clean/opaque decal regions (e.g. (0.98, 0.01) or opaque bumper strip)
        are excluded from the dedicated lamp shatter pool while preserving the general scratch pool."""
        from dsfforza.convert.damage.core import Box
        from dsfforza.convert.damage.uv import Uv1Field

        host_lights_mat = b"\xaa" * 8
        # Synthetic 64x64 decal alpha: opaque (255) everywhere except shatter cavity around u=0.625..0.6875, v=0.3125..0.4375
        decal_alpha = np.full((64, 64), 255, dtype=np.uint8)
        decal_alpha[20:28, 40:44] = 16

        pts = [
            [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],  # 0: clean-corner lit tri on panel (21, 24)
            [[0.1, 0.0, 0.0], [1.1, 0.0, 0.0], [0.1, 1.0, 0.0]],  # 1: opaque non-corner lit tri on panel (21, 24)
            [[-1.0, 0.0, 0.0], [0.0, 0.0, 0.0], [-1.0, 1.0, 0.0]],  # 2: shatter-bearing lit tri on panel (15, 18)
        ]
        meta = [
            (
                [[[0.98, 0.01]] * 3, [[0.20, 0.02]] * 3, [[0.65, 0.36]] * 3],
                [(21, 24), (21, 24), (15, 18)],
                host_lights_mat,
                True,
                [True, True, True],
                [0.0, 0.0, 0.0],
                [0.0, 0.0, 0.0],
                [1.0, 1.0, 1.0],
            ),
        ]
        out_tris, lamp_tris = Uv1Field._build_uv1_tris(pts, meta)
        self.assertEqual(lamp_tris, {0, 1, 2})
        box = Box((-2.0, -2.0, -2.0), (2.0, 2.0, 2.0))

        # 1. With decoded decal_alpha: both clean-corner (0) and opaque strip (1) are excluded from lamp pool
        uvf = Uv1Field(out_tris, box, lamp_tris=lamp_tris, decal_alpha=decal_alpha)
        self.assertNotIn(("lamp_p", (21, 24)), uvf.groups)
        self.assertIn(("lamp_p", (15, 18)), uvf.groups)
        self.assertEqual(uvf.groups[("lamp",)].values, [2])

        # Querying near triangle 0 with lamp=True routes onto shatter-bearing triangle 2 (0.65, 0.36)
        optics_uid = b"\xfe\x12\x00\x01\x02\x03\x04\x2d"
        hit = uvf.lookup((0.2, 0.2, 0.0), (21, 24), optics_uid, False, False, (0.0, 0.0, 1.0), None, lamp=True)
        self.assertAlmostEqual(hit[0][0], 0.65, places=5)
        self.assertAlmostEqual(hit[0][1], 0.36, places=5)

        # General non-lamp pool still contains all 3 triangles unchanged
        uvf_base = Uv1Field(out_tris, box)
        self.assertEqual(
            uvf.lookup((0.2, 0.2, 0.0), (21, 24), host_lights_mat, True, False, (0.0, 0.0, 1.0), None, lamp=False),
            uvf_base.lookup((0.2, 0.2, 0.0), (21, 24), host_lights_mat, True, False, (0.0, 0.0, 1.0), None, lamp=False),
        )

        # 2. Fallback when decal_alpha is None still excludes the clean opaque corner (0.98, 0.01)
        uvf_fallback = Uv1Field(out_tris, box, lamp_tris=lamp_tris, decal_alpha=None)
        self.assertNotIn(0, uvf_fallback.groups[("lamp",)].values)
        self.assertIn(2, uvf_fallback.groups[("lamp",)].values)


class TestLampCoverEmissionAndEnvDampner(unittest.TestCase):
    """Issue #751: Forza DynamicEnvLightmapDampner and sqrt-RT HDR cover emission compositing."""

    def test_cover_spec_env_dampner_defaults_and_override(self) -> None:
        """Shared Normal.xml: lights_glass DynamicEnvLightmapDampner=0.0, plain glass=0.3."""
        lg = ls.cover_spec("lights_glass", {}, is_rear=True)
        gl = ls.cover_spec("glass", {})
        self.assertEqual(lg.env_dampner, 0.0)
        self.assertTrue(lg.is_rear)
        self.assertAlmostEqual(gl.env_dampner, 0.3, places=6)
        self.assertFalse(gl.is_rear)
        # Distinct front/rear keys isolate front vs rear lights_glass MACOs
        lg_front = ls.cover_spec("lights_glass", {}, is_rear=False)
        self.assertNotEqual(lg, lg_front)
        # Explicit per-car override is respected
        lg_ov = ls.cover_spec("lights_glass", {"lights_glass": {"dynamicenvlightmapdampner": 0.45}})
        self.assertAlmostEqual(lg_ov.env_dampner, 0.45, places=6)

    def test_cover_glow_scale_matches_forza_tail_reverse_indicator(self) -> None:
        """cover_glow_scale returns exact unclamped Forza/DSF linear emission ratios."""
        # MAZ_RX7_90 tail_light_on BrakeColor=3.6 -> srgb_to_lin(3.6) / 2.938775 = 6.71363
        sc_rx7 = ls.cover_glow_scale("tail_light_on", {})
        self.assertIsNotNone(sc_rx7)
        self.assertAlmostEqual(sc_rx7, 19.72985 / ls.DSF_BRAKE_RED_LIN, places=3)
        # FER_512TR_91 tail_light BrakeColor=15.0 -> srgb_to_lin(15.0) / 2.938775 = 200.64
        sc_512 = ls.cover_glow_scale("tail_light", {"tail_light": {"brakecolor": (15.0, 0.0, 0.0, 1.0)}})
        self.assertIsNotNone(sc_512)
        self.assertGreater(sc_512, 200.0)
        # Reverse light (default 1.0 / 5.0 = 0.2; ReverseLightColor=7.0 -> ~19.12)
        sc_rev_def = ls.cover_glow_scale("reverse_light", {})
        self.assertAlmostEqual(sc_rev_def, 1.0 / ls.DSF_REV_WHITE_LIN, places=5)
        sc_rev_7 = ls.cover_glow_scale("reverse_light", {"reverse_light": {"reverselightcolor": (7.0, 7.0, 7.0, 1.0)}})
        self.assertGreater(sc_rev_7, 19.0)
        # Indicator (default 1.0 / 2.5 = 0.4)
        self.assertAlmostEqual(ls.cover_glow_scale("indicator_left", {}), 1.0 / ls.DSF_IND_AMBER_LIN, places=5)
        # Non-emitting techniques return None
        self.assertIsNone(ls.cover_glow_scale("lights_glass", {}))
        self.assertIsNone(ls.cover_glow_scale("tail_light_off", {}))
        self.assertIsNone(ls.cover_glow_scale("reflector", {}))

    def test_shade_optics_cover_reconstructs_exact_forza_sqrt_rt_blend(self) -> None:
        """Exact Forza sqrt-RT blend (a*sqrt(C) + (1-a)*sqrt(B_forza))^2 across RX7, 512TR, NSX, Z06."""
        import math

        n = np.array([[0.0, 0.0, 1.0]], np.float32)
        ray = np.array([[0.0, 0.0, -1.0]], np.float32)
        light = np.array([0.0, 0.0, 1.0], np.float32)
        uv = np.array([[0.5, 0.5]], np.float32)
        occ = np.array([0.2], np.float32)  # shadow (lit = 0.32)
        lighting = cr.Lighting(key=0.0, ambient=0.0, env=0.6)

        cases = [
            # Columns: label, max_opacity, tex_a, brake_lin, lamp_lin
            ("MAZ_RX7_90_run", 0.90, 224 / 255, 19.72985, ls.DSF_RUN_RED_LIN),
            ("FER_512TR_91_brk", 1.00, 252 / 255, 589.66, ls.DSF_BRAKE_RED_LIN),
            ("ACU_NSX_05_brk", 0.95, 238 / 255, 12.78, ls.DSF_BRAKE_RED_LIN),
            ("CHE_Z06_02_brk", 0.95, 240 / 255, 25.33, ls.DSF_BRAKE_RED_LIN),
        ]
        for label, max_op, tex_a, brake_lin, lc_r in cases:
            m_emit = brake_lin / ls.DSF_BRAKE_RED_LIN
            m_dsf = min(m_emit, 1.0)
            tex = np.array([[[0.45, 0.01, 0.01, tex_a]]], np.float32)
            # Linear emit texture: R=sqrt(M_emit/M_max)=1.0, A=M_dsf
            emit_tex = np.array([[[1.0, 1.0, 1.0, m_dsf]]], np.float32)
            opt_off = cr.Optics(
                "cover",
                glass_color=(0.7, 0.7, 0.7, 0.3),
                max_opacity=max_op,
                f0=0.04,
                fresnel_scalar=0.6,
                is_textured=True,
                env_dampner=0.0,
                emit_max=0.0,
            )
            opt_on = cr.Optics(
                "cover",
                glass_color=(0.7, 0.7, 0.7, 0.3),
                max_opacity=max_op,
                f0=0.04,
                fresnel_scalar=0.6,
                is_textured=True,
                env_dampner=0.0,
                emit_max=m_emit,
                emit_uv=(1.0, 1.0, 0.0, 0.0),
            )
            mat_off = cr.Material("optics_cover", tex, np.zeros(3, np.float32), optics=opt_off)
            mat_on = cr.Material("optics_cover", tex, np.zeros(3, np.float32), optics=opt_on, emit_texture=emit_tex)
            lamp = np.array([0], np.int32)
            lamp_rgb = np.array([[lc_r, 0.0, 0.0]], np.float32)

            add_off, thru = cr._shade_optics_cover(mat_off, light, n, uv, ray, occ, lighting, lamp, lamp_rgb)
            add_on, thru_on = cr._shade_optics_cover(mat_on, light, n, uv, ray, occ, lighting, lamp, lamp_rgb)
            np.testing.assert_allclose(thru_on, thru, atol=1e-6)

            # Composite over DSF backing emission B_dsf = m_dsf * lc_r (assuming B_base = 0)
            b_dsf = m_dsf * lc_r
            b_forza = m_emit * lc_r
            out_r = float(add_on[0, 0] + thru_on[0, 0] * b_dsf)
            a = min(max(max(tex_a, 0.3) + 0.6 * 0.04, 0.0), max_op)
            c_r = float(add_off[0, 0]) / (a * a)
            forza_r = (a * math.sqrt(c_r) + (1.0 - a) * math.sqrt(b_forza)) ** 2
            self.assertAlmostEqual(out_r, forza_r, places=3, msg=label)

            # Broken/off lamp (lamp_rgb = 0) adds zero emission
            add_zero, _ = cr._shade_optics_cover(
                mat_on, light, n, uv, ray, occ, lighting, lamp, np.zeros((1, 3), np.float32)
            )
            np.testing.assert_allclose(add_zero, add_off, atol=1e-6)

        # Shadow reflection preservation: env_dampner=0.0 stays un-darkened in shadow vs env_dampner=1.0
        tex_r = np.array([[[0.5, 0.5, 0.5, 0.5]]], np.float32)
        opt_d0 = cr.Optics("cover", is_textured=True, env_dampner=0.0, f0=0.2, fresnel_scalar=1.0)
        opt_d1 = cr.Optics("cover", is_textured=True, env_dampner=1.0, f0=0.2, fresnel_scalar=1.0)
        add_d0, _ = cr._shade_optics_cover(
            cr.Material("optics_cover", tex_r, np.zeros(3, np.float32), optics=opt_d0),
            light,
            n,
            uv,
            ray,
            occ,
            lighting,
        )
        add_d1, _ = cr._shade_optics_cover(
            cr.Material("optics_cover", tex_r, np.zeros(3, np.float32), optics=opt_d1),
            light,
            n,
            uv,
            ray,
            occ,
            lighting,
        )
        # At occ=0.2, lit=0.32 -> env_dampner=0 gives 1/0.32 = 3.125x stronger env reflection than dampner=1
        self.assertAlmostEqual(float(add_d0[0, 0] / add_d1[0, 0]), 1.0 / 0.32, places=3)

    def test_v4_cover_emit_map_packs_four_channels_without_slicing(self) -> None:
        """v4 unsplit rear lights_glass packs tail (A), reverse (R), and indicator (G) into ONE linear DXT5 DDS."""
        import tempfile
        from types import SimpleNamespace

        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza2dsf
        from dsfforza.convert import forza_materials as fm
        from dsfforza.formats import dds as dds_fmt

        def _quad(x0: float, x1: float, z: float, u0: float, u1: float):
            return [
                SimpleNamespace(position=(x0, 0.0, z), normal=(0.0, 0.0, 1.0), uv0=(u0, 0.1)),
                SimpleNamespace(position=(x1, 0.0, z), normal=(0.0, 0.0, 1.0), uv0=(u1, 0.1)),
                SimpleNamespace(position=(x1, 0.4, z), normal=(0.0, 0.0, 1.0), uv0=(u1, 0.4)),
                SimpleNamespace(position=(x0, 0.4, z), normal=(0.0, 0.0, 1.0), uv0=(u0, 0.4)),
            ]

        quad_tris = [(0, 1, 2), (0, 2, 3)]
        back_tris = [(0, 2, 1), (0, 3, 2)]  # back-facing reflector shell (culled by GPU D3DCULL_CW)
        sub_tail = SimpleNamespace(lod=1, material="tail_light_on", triangles=lambda: quad_tris)
        sub_rev = SimpleNamespace(lod=1, material="reverse_light", triangles=lambda: quad_tris)
        sub_back = SimpleNamespace(lod=1, material="textured_reflector", triangles=lambda: back_tris)
        sub_cov = SimpleNamespace(lod=1, material="lights_glass", triangles=lambda: quad_tris)
        pools = {
            id(sub_tail): _quad(-0.4, 0.0, 2.0, 0.1, 0.4),
            id(sub_rev): _quad(0.0, 0.4, 2.0, 0.6, 0.9),
            id(sub_back): _quad(-0.4, 0.0, 2.03, 0.1, 0.4),
            id(sub_cov): _quad(-0.4, 0.4, 2.05, 0.1, 0.9),
        }
        sec = SimpleNamespace(
            name="taillightL",
            subsections=[sub_tail, sub_rev, sub_back, sub_cov],
            vertices_for=lambda s: pools[id(s)],
        )

        # Synthetic 64x64 bright red/white lights texture (FM4 PWL R=G=B=255 -> mask=1.0, A=230)
        w = h = 64
        img = np.full((h, w, 4), 255, dtype=np.uint8)
        img[:, :, 3] = 230
        raw_bytes = img.tobytes()

        with tempfile.TemporaryDirectory() as td:
            car_dir = Path(td) / "fm4" / "TEST_Car_90"
            car_dir.mkdir(parents=True)
            (car_dir / "ShaderSettings.xml").write_text("<ShaderSettings/>", encoding="utf-8")
            tex = dm.Texturing(car_dir, size=(256, 256), native_optics=True)
            tex.families = (fm.LIGHTS, fm.LIGHTS_RAW)
            tex.src_sizes = {fm.LIGHTS: (w, h), fm.LIGHTS_RAW: (w, h)}
            tex.atlases = SimpleNamespace(get=lambda _f: (w, h, bytearray(raw_bytes)))
            tex._raw_lights_rgba = raw_bytes
            r_raw = dm.Region(fm.LIGHTS_RAW, (0, 0, w, h))
            r_raw.dst, r_raw.size = (0, 0), (w, h)
            tex.regions = {fm.LIGHTS: [r_raw], fm.LIGHTS_RAW: [r_raw]}
            tex.scale = {fm.LIGHTS: 1.0, fm.LIGHTS_RAW: 1.0}
            tex.owners = {(id(sub_cov), 0): 0, (id(sub_cov), 1): 0}
            tex.atlas_subs = {id(sub_tail), id(sub_rev), id(sub_back), id(sub_cov)}
            tex.optics_cov_specs = [ls.cover_spec("lights_glass", {}, is_rear=True)]
            tex.optics_cov_map = {id(sub_cov): 0}
            tex.optics_backing_subs = {
                id(sub_tail): "tail_light_on",
                id(sub_rev): "reverse_light",
                id(sub_back): "textured_reflector",
            }
            uv_id = (0.0, 1.0, 0.0, 1.0)
            tex.resolved = {
                (id(sec), id(s)): fm.SubMaterial(s.material, fm.TEXTURED, fm.LIGHTS_RAW, "textured", uv_id, uv_id)
                for s in (sub_tail, sub_rev, sub_back, sub_cov)
            }
            lb_map = {id(sub_tail): 1, id(sub_rev): 4, id(sub_back): 1, id(sub_cov): 1}
            lamps_stub = SimpleNamespace(
                light_byte=lambda s, _k: lb_map[id(s)],
                sub_light_map=lambda s: {0: lb_map[id(s)], 1: lb_map[id(s)]},
                lamps={
                    ("tail", "L", False, 0): SimpleNamespace(
                        light_id=0, function="tail", side="L", front=False, type=0x18, colour=6
                    ),
                    ("reverse", "L", False, 0): SimpleNamespace(
                        light_id=3, function="reverse", side="L", front=False, type=0x08, colour=8
                    ),
                },
            )
            place = forza2dsf.Placement(0.0, 0.0)
            bundle = tex.build_native_lamp_bundle([sec], lamps_stub, place=place)
            self.assertIsNotNone(bundle)
            self.assertEqual(set(bundle.cover_emits), {"rear"})
            ce = bundle.cover_emits["rear"]
            # Linear DXT5 header (sRGB flag 0x8000 is clear)
            self.assertEqual(struct.unpack_from("<I", ce.dds, 0x6C)[0] & 0x8000, 0)
            # ch0 = tail (A channel, slot 1, col0 = 19.72985), ch1 = reverse (R channel, slot 4, col1 = 1.0)
            self.assertEqual(ce.channels.slot_l[0], 1.0)
            self.assertEqual(ce.channels.slot_l[1], 4.0)
            self.assertAlmostEqual(ce.channels.col0[0], 19.72985, places=2)
            self.assertAlmostEqual(ce.channels.col1[0], 1.0, places=3)
            ew, eh, px = dds_fmt.decode_dds(ce.dds)
            arr = np.frombuffer(bytes(px), np.uint8).reshape(eh, ew, 4)
            # Left half (x in [-0.4, 0.0]) carries ch0=tail in A (high) and ch1=reverse in R (low);
            # right half (x in [0.0, 0.4]) carries ch1=reverse in R (high) and ch0=tail in A (low).
            self.assertGreater(float(arr[eh // 4 : 3 * eh // 4, ew // 8 : 3 * ew // 8, 3].mean()), 200.0)
            self.assertLess(float(arr[eh // 4 : 3 * eh // 4, ew // 8 : 3 * ew // 8, 0].mean()), 5.0)
            self.assertGreater(float(arr[eh // 4 : 3 * eh // 4, 5 * ew // 8 : 7 * ew // 8, 0].mean()), 200.0)
            self.assertLess(float(arr[eh // 4 : 3 * eh // 4, 5 * ew // 8 : 7 * ew // 8, 3].mean()), 5.0)
            self.assertLess(ce.emit_uv[0], 0.0)  # DSF x = -x_forza flips horizontal scale
            self.assertGreater(ce.emit_uv[1], 1.0)

    def test_v4_cover_uniform_vs_slots_split_left_right_without_s9_emission(self) -> None:
        """v4 FORZA_LampCover evaluates L/R channels via p0.x >= 0 and uniform VS slot indices,
        completely independent of cover vertex s9.z, and matches Forza sqrt-RT over HDR backing."""
        import math

        n = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 1.0]], np.float32)
        ray = np.array([[0.0, 0.0, -1.0], [0.0, 0.0, -1.0]], np.float32)
        light = np.array([0.0, 0.0, 1.0], np.float32)
        uv = np.array([[0.5, 0.5], [0.5, 0.5]], np.float32)
        occ = np.array([0.2, 0.2], np.float32)
        lighting = cr.Lighting(key=0.0, ambient=0.0, env=0.6)
        tex = np.array([[[0.45, 0.01, 0.01, 224 / 255]]], np.float32)
        # 4-channel emit texture: A=ch0 (tail=1.0), R=ch1 (rev=0.0), G=ch2 (ind=1.0), B=ch3 (0.0)
        emit_tex = np.array([[[0.0, 1.0, 0.0, 1.0]]], np.float32)

        # Left indicator (slot 3) is ON, right indicator (slot 4) is OFF; tail (slot 1) is braking.
        tail_inv = 1.0 / ls.DSF_BRAKE_RED_LIN
        ind_inv = 1.0 / ls.DSF_IND_AMBER_LIN
        opt_v4 = cr.Optics(
            "cover",
            glass_color=(0.7, 0.7, 0.7, 0.3),
            max_opacity=0.90,
            f0=0.04,
            fresnel_scalar=0.6,
            is_textured=True,
            env_dampner=0.0,
            emit_uv=(0.0, 0.0, 0.5, 0.5),
            emit_max=1.0,
            cover_v4=True,
            cover_slot_l=(1.0, 0.0, 3.0, 0.0),
            cover_slot_r=(1.0, 0.0, 4.0, 0.0),
            cover_inv_scale=(tail_inv, 0.0, ind_inv, 0.0),
            cover_col0=(43.3, 0.0, 0.0),
            cover_col0_run=(2.0, 0.0, 0.0),
            cover_run_lvl0=0.2,
            cover_col2=(2.0, 0.8, 0.0),
        )
        mat_v4 = cr.Material("optics_cover", tex, np.zeros(3, np.float32), optics=opt_v4, emit_texture=emit_tex)
        mat_off = cr.Material(
            "optics_cover",
            tex,
            np.zeros(3, np.float32),
            optics=cr.Optics(
                "cover",
                glass_color=(0.7, 0.7, 0.7, 0.3),
                max_opacity=0.90,
                f0=0.04,
                fresnel_scalar=0.6,
                is_textured=True,
                env_dampner=0.0,
            ),
        )
        # Pixel 0 at DSF x=+0.5 (left), Pixel 1 at DSF x=-0.5 (right). Cover vertex lamp=-1 (no s9.z!).
        pos_dsf = np.array([[0.5, 0.5, -2.0], [-0.5, 0.5, -2.0]], np.float32)
        lamp_by_byte = {1: 0, 3: 1, 4: 2}
        lamp_rgb = np.array(
            [
                [ls.DSF_BRAKE_RED_LIN, 0.0, 0.0],  # slot 1: full brake
                [ls.DSF_IND_AMBER_LIN, 0.5 * ls.DSF_IND_AMBER_LIN, 0.0],  # slot 3 (left ind): ON
                [0.0, 0.0, 0.0],  # slot 4 (right ind): OFF
            ],
            np.float32,
        )
        add_off, thru = cr._shade_optics_cover(mat_off, light, n, uv, ray, occ, lighting)
        add_on, thru_on = cr._shade_optics_cover(
            mat_v4, light, n, uv, ray, occ, lighting, np.array([-1, -1], np.int32), lamp_rgb, pos_dsf, lamp_by_byte
        )
        np.testing.assert_allclose(thru_on, thru, atol=1e-6)
        a = min(max(max(224 / 255, 0.3) + 0.6 * 0.04, 0.0), 0.90)
        # Left pixel receives tail (43.3,0,0) + left indicator (2.0,0.8,0) = (45.3, 0.8, 0)
        # Right pixel receives tail (43.3,0,0) ONLY (right indicator is OFF!)
        for px_i, b_forza in ((0, (45.3, 0.8, 0.0)), (1, (43.3, 0.0, 0.0))):
            for c in range(3):
                c_cov = float(add_off[px_i, c]) / (a * a)
                # Unclamped HDR backing in A16B16G16R16F + v4 cross-term in cover add:
                out_c = float(add_on[px_i, c] + thru_on[px_i, 0] * b_forza[c])
                want_c = (a * math.sqrt(max(c_cov, 0.0)) + (1.0 - a) * math.sqrt(b_forza[c])) ** 2
                self.assertAlmostEqual(out_c, want_c, places=3, msg=(px_i, c))
        # Left pixel green channel has indicator cross-term (>> unlit cover green); right pixel stays unlit.
        self.assertGreater(float(add_on[0, 1]), float(add_off[0, 1]) * 100.0)
        self.assertAlmostEqual(float(add_on[1, 1]), float(add_off[1, 1]), places=5)

    def test_real_cache_v4_native_lamps_and_unsplit_cover_emits(self) -> None:
        """Real-car v4 regression on FOR_CountrySquire_66, AMC_Gremlin_73, LOT_EspritTurbo_80, and ULT_GTR_12
        (skipped when out/cache is unavailable in CI): unsplit 4-channel cover emit maps + native backing specs."""
        from dsfforza import REPO
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.convert import forza2dsf, lights
        from dsfforza.convert import forza_materials as fm
        from dsfforza.formats import dds as dds_fmt
        from dsfforza.formats import upvh

        vanilla = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
        cache = REPO / "out" / "cache" / "fm4"
        if not vanilla.is_file() or not (cache / "LOT_EspritTurbo_80" / "LOT_EspritTurbo_80.carbin").is_file():
            self.skipTest("local out/vanilla and out/cache not present")
        with vanilla.open("rb") as vs:
            root = chnk.read_chunk(vs, 0)
            u135 = chnk.leaf_bytes(
                vs, chnk.child(chnk.child(upvh.entries_for(vs, root.entries, 135, None)[0], "NONR"), "UPVH")
            )
        for name in ("FOR_CountrySquire_66", "AMC_Gremlin_73", "LOT_EspritTurbo_80"):
            cdir = cache / name
            car = forza2dsf.load_car(cdir, name)
            tex = dm.Texturing(cdir, size=(512, 512), native_optics=True)
            tex.plan(car.body, {1, 3, 5})
            place = forza2dsf.Placement(0.0, 0.0)
            plan = lights.LampPlan.build(
                car.body,
                place,
                0.0,
                tex.lens_subs,
                lights.texel_sampler(fm.AtlasCache(cdir)),
                lights.seen_sampler(tex.atlases),
                fh1=False,
                native_lenses=tex.native_lens_subs,
                drawn_lods=frozenset({1, 3, 5}),
            ).assign(u135)
            if plan.fallback_lenses:
                tex.drop_native_optics(plan.fallback_lenses)
            active = set(tex.optics_mul_map) | set(tex.optics_cov_map)
            if active:
                plan.bind_native_optics(car.body, place, 0.0, active)
            bundle = tex.build_native_lamp_bundle(car.body, plan, place=place)
            self.assertIsNotNone(bundle, name)
            self.assertTrue(bundle.backing_specs, name)
            expected_ends = {"front", "rear"} if name == "LOT_EspritTurbo_80" else {"rear"}
            self.assertEqual(set(bundle.cover_emits), expected_ends, name)
            # Every stored mip level (0..mip_count-1) of each per-end 4-channel DXT5 map decodes cleanly.
            for end, ce in bundle.cover_emits.items():
                dds_b = ce.dds
                h0, w0 = struct.unpack_from("<II", dds_b, 12)
                mip_count = struct.unpack_from("<I", dds_b, 28)[0]
                self.assertGreaterEqual(w0, 64)
                self.assertGreaterEqual(h0, 32)
                self.assertGreaterEqual(mip_count, 2)
                off = dds_fmt.DDS_HEADER_SIZE
                mw, mh = w0, h0
                for mip in range(mip_count):
                    nb = max(1, (mw + 3) // 4) * max(1, (mh + 3) // 4) * 16
                    mip_dds = dm.dds_header(mw, mh, 1, template=None, fourcc=b"DXT5") + dds_b[off : off + nb]
                    dw, dh, px = dds_fmt.decode_dds(mip_dds)
                    self.assertEqual((dw, dh), (mw, mh), (name, end, mip))
                    self.assertEqual(len(px), mw * mh * 4, (name, end, mip))
                    off += nb
                    mw, mh = max(1, mw // 2), max(1, mh // 2)
                self.assertEqual(off, len(dds_b), (name, end))
            if name == "LOT_EspritTurbo_80":
                # Esprit's inner lights_glass sits behind outer detail_glass_* (+4.0 mm) with 1 rear + 1 front spec.
                rear_cov = [s for s in tex.optics_cov_specs if s.is_rear]
                self.assertEqual(len(rear_cov), 1)
                self.assertTrue(rear_cov[0].behind_lens)
        # Equivalent front and rear lights_glass covers split only by end (at most 2 specs, zero per-function clones).
        ult_dir = REPO / "out" / "cache" / "fh1" / "ULT_GTR_12"
        if ult_dir.is_dir():
            ult = forza2dsf.load_car(ult_dir, "ULT_GTR_12")
            tex_u = dm.Texturing(ult_dir, size=(512, 512), native_optics=True)
            tex_u.plan(ult.body, {1, 3, 5})
            tex_cov_specs = [s for s in tex_u.optics_cov_specs if s.is_textured]
            self.assertLessEqual(len(tex_cov_specs), 2)

    def test_add_geometry_routes_multi_spec_sub_via_sub_tri_materials(self) -> None:
        """v4: add_geometry routes triangles of a multi-spec backing/dual-end cover subsection via sub_tri_materials()."""
        from types import SimpleNamespace

        from dsfforza.convert.forza2dsf import Placement
        from dsfforza.convert.forza2dsf import geometry as f2d_geom

        base_uid = b"\x11" * 8
        tail_uid = b"\x22" * 8
        rev_uid = b"\x33" * 8
        verts = [
            SimpleNamespace(
                position=(float(i) * 0.1, 0.5, 2.0), normal=(0.0, 0.0, 1.0), uv0=(0.5, 0.5), uv1=(0.0, 0.0), extra=()
            )
            for i in range(6)
        ]
        tris = [(0, 1, 2), (1, 2, 3), (3, 4, 5)]  # k=0 tail, k=1 reverse, k=2 unlit
        sub = SimpleNamespace(lod=1, material="tail_light", uv_transform=(0.0, 1.0, 0.0, 1.0), triangles=lambda: tris)
        sec = SimpleNamespace(name="taillightL", subsections=[sub], vertices_for=lambda _s: verts)
        lb_for_k = {0: 4, 1: 2, 2: 0}
        lamps_stub = SimpleNamespace(
            light_byte=lambda _s, k: lb_for_k[k],
            sub_light_map=lambda _s: lb_for_k,
            s9=lambda _s, k, base: base[:2] + bytes([lb_for_k[k]]) + base[3:],
        )
        tex_stub = SimpleNamespace(
            material=lambda _sec, _sub, _shared: base_uid,
            paint_uv=(0.0, 0.0),
            sub_tri_materials=lambda _sec, _sub, _m, _lamps, _ks: {tail_uid: [0], rev_uid: [1], base_uid: [2]},
            sub_uv_fn=lambda _sec, _sub: lambda _k, raw: (raw, None),
        )
        recorded: dict[bytes, int] = {}

        class _Builder:
            def __init__(self) -> None:
                self.layout = {base_uid: (32, 5), tail_uid: (32, 5), rev_uid: (32, 5)}

            def add_flat(self, mat, _raw, tri_idx):
                recorded[mat] = recorded.get(mat, 0) + len(tri_idx) // 3
                return mat

        f2d_geom.add_geometry(
            _Builder(), [sec], 1, Placement(0.0, 0.0), False, textures=tex_stub, lamps=lamps_stub, sky_map={}
        )
        self.assertEqual(recorded, {tail_uid: 1, rev_uid: 1, base_uid: 1})

    def test_encode_cover_emit_v4_dds_preserves_linear_energy_across_mips(self) -> None:
        """v4: Linear-space downsampling before sqrt encoding preserves mip-1 emission energy on all 4 channels."""
        from dsfforza.convert import dsf_materials as dm
        from dsfforza.formats import dds as dds_fmt

        ew, eh = 64, 32
        ch = np.zeros((4, eh, ew), dtype=np.float64)
        # Alternating columns of 0 and 1.0 -> linear mean = 0.5 on ch0 (A) and ch1 (R)
        ch[0, :, ::2] = 1.0
        ch[1, :, 1::2] = 0.8
        emit_dds = dm.Texturing._encode_cover_emit_v4_dds(ch, ew, eh)
        self.assertIsNotNone(emit_dds)
        mips = struct.unpack_from("<I", emit_dds, 28)[0]
        self.assertGreaterEqual(mips, 2)
        mip1_off = 128 + ew * eh
        mip1_w, mip1_h = ew // 2, eh // 2
        mip1_dds = (
            dm.dds_header(mip1_w, mip1_h, 1, template=None, fourcc=b"DXT5")
            + emit_dds[mip1_off : mip1_off + mip1_w * mip1_h]
        )
        _, _, px1 = dds_fmt.decode_dds(mip1_dds)
        arr1 = np.frombuffer(bytes(px1), np.uint8).reshape(mip1_h, mip1_w, 4).astype(np.float64) / 255.0
        # ch0 -> A, ch1 -> R, ch2 -> G, ch3 -> B (each stored as sqrt(mask))
        self.assertAlmostEqual(float((arr1[..., 3] ** 2).mean()), 0.5, delta=0.05)
        self.assertAlmostEqual(float((arr1[..., 0] ** 2).mean()), 0.4, delta=0.05)
        self.assertLess(float((arr1[..., 1] ** 2).mean()), 0.01)
        self.assertLess(float((arr1[..., 2] ** 2).mean()), 0.01)

    def test_asi_and_capabilities_ship_v4_only(self) -> None:
        """ASI ships all 9 active v4 GPCHs and advertises archive.lamp_shaders_v4 only."""
        from dsfforza import REPO
        from dsfforza.build import dsfcar

        patch_h = (REPO / "tools/asi/src/patch.h").read_text(encoding="utf-8")
        self.assertNotIn("archive.lamp_shaders_v3", patch_h)
        self.assertIn("archive.lamp_shaders_v4", patch_h)
        self.assertNotIn("archive.lamp_shaders_v3", dsfcar.CAPABILITIES)
        self.assertIn("archive.lamp_shaders_v4", dsfcar.CAPABILITIES)
        asi_hdr = (REPO / "tools/asi/src/lamp_shaders_data.h").read_text(encoding="utf-8")
        self.assertIn("kLampGpchCount = 9", asi_hdr)
        self.assertNotIn("0x00000064F024A024ULL", asi_hdr)
        self.assertNotIn("0x00000064F024A025ULL", asi_hdr)
        for h in (0xF024A034, 0xF024A035, 0xF024A036, 0xF024A037, 0xF024A038, 0xF024A039):
            self.assertIn(f"0x00000064{h:08X}ULL", asi_hdr)

    def test_dsfcar_rejects_retired_v1_v2_and_v3_everywhere(self) -> None:
        """Retired v1/v2/v3 cover UIDs are rejected on write, validate, and read;
        active v4 packages require archive.lamp_shaders_v4."""
        import json
        import tempfile
        import zipfile

        from tests.test_dsfcar import vehc as make_vehc

        from dsfforza.build import car_manager, dsfcar
        from dsfforza.formats.vehicles import VSCT_RECORD

        def _pkg_car_sp(*gp_uids: bytes) -> bytes:
            marcs = []
            for gp_uid in gp_uids:
                marh_data = bytearray(40)
                struct.pack_into("<I", marh_data, 0, next(iter(ls.COLOUR_PASSES)))
                marh_data[16:24] = gp_uid
                marcs.append(_container("MARC", [_leaf("MARH", bytes(marh_data))]))
            full_v = make_vehc(1)
            full_v.children.append(_container("MDXN", [_container("DRSP", [_container("MACO", marcs)])]))
            records = b"".join(VSCT_RECORD.pack(266, 1, 2, 3, b"host", *range(6)) for _ in range(3))
            out = io.BytesIO()
            chnk.write_chunk(out, None, [full_v, make_vehc(None), make_vehc(None), _leaf("VSCT", records)])
            return out.getvalue()

        def _manifest(reqs: list[str], car_sp: bytes) -> dict:
            return {
                "format": dsfcar.FORMAT,
                "format_version": dsfcar.FORMAT_VERSION,
                "key": "forza.fm4.TEST_Car_90",
                "version": 1,
                "requires": reqs,
                "car": {"file": dsfcar.CAR, "sha256": dsfcar.sha256(car_sp), "model_id": 1, "host": 266},
                "names": {"display": "Test", "make": "Test", "model": "Car", "maker_group": "TEST"},
                "garage": {"speed": 0.5, "strength": 0.5, "drift": 0.5},
                "images": {},
            }

        # ALL retired v1, v2, and v3 cover UIDs are uniformly rejected everywhere
        for retired_hash in (0xF024A001, 0xF024A004, 0xF024A014, 0xF024A015, 0xF024A024, 0xF024A025):
            car_sp = _pkg_car_sp(struct.pack("<II", retired_hash, 100))
            with self.assertRaises(ValueError):
                dsfcar._car_sp_uses_lamp_shaders(car_sp)
            probs = dsfcar.car_sp_problems(car_sp, 1, 266)
            self.assertTrue(any("retired lamp-optics GPCH" in p for p in probs), probs)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            v1_sp = _pkg_car_sp(struct.pack("<II", 0xF024A004, 100))
            v2_sp = _pkg_car_sp(ls.UID_LAMP_COVER_FULL_V2)
            v3_sp = _pkg_car_sp(ls.UID_LAMP_COVER_FULL_V3)
            v4_sp = _pkg_car_sp(ls.UID_LAMP_COVER_FULL)
            bak_sp = _pkg_car_sp(ls.UID_LAMP_BACKING_FULL)
            gls_sp = _pkg_car_sp(ls.UID_LAMP_GLASS_FULL)
            lens_sp = _pkg_car_sp(ls.UID_LENS_MUL)

            # Writing a package with retired v1/v2/v3 cover UIDs fails loudly
            for label, bad_sp in (("v1", v1_sp), ("v2", v2_sp), ("v3", v3_sp)):
                with self.assertRaises(ValueError, msg=label):
                    dsfcar.write(
                        td_p / f"new_from_{label}.dsfcar",
                        _manifest(["archive.packages", "archive.ids", "archive.lamp_shaders_v4"], bad_sp),
                        bad_sp,
                        {},
                    )
            # Writing a v4/backing/glass/lens package without archive.lamp_shaders_v4 fails loudly
            for label, good_sp in (("v4", v4_sp), ("bak", bak_sp), ("gls", gls_sp), ("lens", lens_sp)):
                with self.assertRaises(ValueError, msg=label) as ctx:
                    dsfcar.write(
                        td_p / f"bad_{label}.dsfcar",
                        _manifest(["archive.packages", "archive.ids"], good_sp),
                        good_sp,
                        {},
                    )
                self.assertIn("archive.lamp_shaders_v4", str(ctx.exception))

            # Validating & reading hand-crafted .dsfcar archives with retired v1/v2/v3 UIDs fails loudly
            for label, bad_sp, reqs in (
                ("v1", v1_sp, ["archive.packages", "archive.ids", "archive.lamp_shaders_v4"]),
                ("v2", v2_sp, ["archive.packages", "archive.ids", "archive.lamp_shaders_v4"]),
                ("v3_with_v4_req", v3_sp, ["archive.packages", "archive.ids", "archive.lamp_shaders_v4"]),
                ("v3_with_v3_req", v3_sp, ["archive.packages", "archive.ids", "archive.lamp_shaders_v3"]),
            ):
                pkg = td_p / f"existing_{label}.dsfcar"
                with zipfile.ZipFile(pkg, "w", zipfile.ZIP_STORED) as z:
                    z.writestr(dsfcar.MANIFEST, json.dumps(_manifest(reqs, bad_sp)))
                    z.writestr(dsfcar.CAR, bad_sp)
                probs = dsfcar.validate(pkg)
                self.assertTrue(any("retired lamp-optics GPCH" in p for p in probs), (label, probs))
                with self.assertRaises(ValueError, msg=label):
                    dsfcar.read(pkg)

            # A v4 .dsfcar writes, validates, reads, and passes check_plugin on a v4-only ASI
            v4_pkg = dsfcar.write(
                td_p / "new_v4.dsfcar",
                _manifest(["archive.packages", "archive.ids", "archive.lamp_shaders_v4"], v4_sp),
                v4_sp,
                {},
            )
            self.assertEqual(dsfcar.validate(v4_pkg), [])
            _, read_sp, _ = dsfcar.read(v4_pkg)
            self.assertEqual(read_sp, v4_sp)
            fake_v4_asi = td_p / "dsfcars.asi"
            fake_v4_asi.write_bytes(
                b"DSFCARS-CAPABILITIES: archive.packages archive.ids lua.packages archive.lamp_shaders_v4\x00"
            )
            car_manager.check_plugin(fake_v4_asi, dsfcar.requires_of(v4_pkg), "v4_only")

    def test_valid_transparent_role_order_allows_inner_and_outer_covers_and_lamp_glass(self) -> None:
        from dsfforza.formats import upvh

        self.assertTrue(upvh._valid_transparent_role_order(["cover", "cover", "mul", "refl", "glass"]))
        self.assertTrue(upvh._valid_transparent_role_order(["mul", "refl", "cover", "glass"]))
        self.assertTrue(
            upvh._valid_transparent_role_order(["lamp_glass", "cover", "mul", "refl", "lamp_glass", "cover", "glass"])
        )
        self.assertTrue(upvh._valid_transparent_role_order(["cover", "mul", "mul", "refl", "refl", "cover", "glass"]))
        self.assertFalse(upvh._valid_transparent_role_order(["mul", "cover", "refl", "glass"]))
        self.assertFalse(upvh._valid_transparent_role_order(["mul", "lamp_glass", "refl"]))
        self.assertFalse(upvh._valid_transparent_role_order(["refl", "mul"]))
        self.assertFalse(upvh._valid_transparent_role_order(["glass", "cover"]))

    def test_inner_cover_orders_before_mul_and_refl_in_modl(self) -> None:
        from dsfforza.convert.forza2dsf import entry as f2d_entry
        from dsfforza.formats import upvh

        mul_uid = b"\x01\x00\x00\x00\x00\x00\x00\x01"
        refl_uid = b"\x02\x00\x00\x00\x00\x00\x00\x01"
        in_cov_uid = b"\x03\x00\x00\x00\x00\x00\x00\x01"
        out_cov_uid = b"\x04\x00\x00\x00\x00\x00\x00\x01"
        lg_uid = b"\x05\x00\x00\x00\x00\x00\x00\x01"
        bak_uid = b"\x06\x00\x00\x00\x00\x00\x00\x01"
        win_uid = dm.GLASS_TEMPLATES[0]
        op_uid = b"\xaa\xbb\xcc\xdd\xee\xff\x00\x11"

        s_op = f2d_entry.NewSub(b"\x10" * 8, op_uid, 32, 0, 0, 3, flag=0)
        s_bak = f2d_entry.NewSub(b"\x16" * 8, bak_uid, 32, 0, 15, 3, flag=5)
        s_win = f2d_entry.NewSub(b"\x11" * 8, win_uid, 28, 0, 3, 3, flag=7)
        s_out = f2d_entry.NewSub(b"\x12" * 8, out_cov_uid, 32, 0, 6, 3, flag=7)
        s_lg = f2d_entry.NewSub(b"\x17" * 8, lg_uid, 32, 0, 18, 3, flag=7)
        s_mul = f2d_entry.NewSub(b"\x13" * 8, mul_uid, 32, 0, 9, 3, flag=7)
        s_refl = f2d_entry.NewSub(b"\x14" * 8, refl_uid, 32, 0, 9, 3, flag=7)
        s_in = f2d_entry.NewSub(b"\x15" * 8, in_cov_uid, 32, 0, 12, 3, flag=7)

        modl = f2d_entry.rebuild_modl(
            _synthetic_modl(1, (4,)),
            {0: {4: [s_op, s_bak, s_win, s_out, s_lg, s_mul, s_in]}},
            sub_twins={s_mul.uid: s_refl},
            optics_order={in_cov_uid: -1, mul_uid: 0, refl_uid: 1, lg_uid: 2, out_cov_uid: 3},
        )
        cnt, off = struct.unpack_from("<II", modl, 0x10 + 0x48)
        self.assertEqual(cnt, 1)
        _mask, n_subs, uid_off, _extra_off = struct.unpack_from("<4I", modl, off)
        uids = [modl[uid_off + i * 8 : uid_off + (i + 1) * 8] for i in range(n_subs)]
        self.assertEqual(uids, [s_in.uid, s_mul.uid, s_refl.uid, s_lg.uid, s_out.uid, s_win.uid, s_op.uid, s_bak.uid])
        uid_role = {
            in_cov_uid: "cover",
            out_cov_uid: "cover",
            mul_uid: "mul",
            refl_uid: "refl",
            lg_uid: "lamp_glass",
            bak_uid: "backing",
        }
        sub_by_uid = {
            s.uid: (s.material, (s.stride, s.base_vertex, s.first_index, s.index_count))
            for s in (s_op, s_bak, s_win, s_out, s_lg, s_mul, s_refl, s_in)
        }
        self.assertEqual(upvh._check_optics_modl(0, modl, uid_role, sub_by_uid), [])

    def test_bind_native_optics_preserves_unsplit_straddling_cover_geometry(self) -> None:
        """v4: bind_native_optics never slices straddling rear covers and binds s9.byte2 only for shatter."""
        from dsfforza.convert import lights
        from dsfforza.formats.carbin import Section, SubSection, Vertex

        def quad_verts(x0: float, x1: float, y0: float, y1: float, z: float) -> list[Vertex]:
            return [
                Vertex((x0, y0, z), (0.0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
                Vertex((x1, y0, z), (1.0, 0.0), (1.0, 0.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
                Vertex((x1, y1, z), (1.0, 1.0), (1.0, 1.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
                Vertex((x0, y1, z), (0.0, 1.0), (0.0, 1.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
            ]

        verts = (
            quad_verts(-0.70, -0.50, 0.40, 0.55, 1.80)  # 0..3: tail_light
            + quad_verts(-0.50, -0.45, 0.40, 0.55, 1.80)  # 4..7: reverse_light
            + quad_verts(-0.75, -0.35, 0.40, 0.55, 1.90)  # 8..11: single straddling lights_glass strip
        )
        sub_tail = SubSection("tail_light", 1, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2, 0, 2, 3])
        sub_rev = SubSection("reverse_light", 1, 4, (0.0, 1.0, 0.0, 1.0), [4, 5, 6, 4, 6, 7])
        sub_cov = SubSection("lights_glass", 1, 4, (0.0, 1.0, 0.0, 1.0), [8, 9, 10, 8, 10, 11])
        sec = Section(
            "taillightL",
            (0.0, 0.0, 0.0),
            (-1.0, 0.0, 0.0),
            (1.0, 1.0, 2.0),
            lod_vertices=verts,
            subsections=[sub_tail, sub_rev, sub_cov],
        )

        k_tail = ("tail", "L", False, 0)
        k_rev = ("reverse", "L", False, 0)
        plan = lights.LampPlan()
        plan.lamps[k_tail] = lights.Lamp(
            "tail", "L", False, lights.RED, per_lod={1: [1.0, [0.60, 0.475, -1.80], [0.0, 0.0, -1.0], 2]}, light_id=3
        )
        plan.lamps[k_rev] = lights.Lamp(
            "reverse",
            "L",
            False,
            lights.WHITE,
            per_lod={1: [1.0, [0.475, 0.475, -1.80], [0.0, 0.0, -1.0], 2]},
            light_id=1,
        )
        for k in (0, 1):
            plan.tri_lamp[(id(sub_tail), k)] = k_tail
            plan.tri_lamp[(id(sub_rev), k)] = k_rev

        class _Place:
            def point(self, p):
                return (-p[0], p[1], -p[2])

            def normal(self, n):
                return (-n[0], n[1], -n[2])

        plan.bind_native_optics([sec], _Place(), 0.0, {id(sub_cov)})
        # Geometry is untouched (still 2 triangles, 12 vertices) and shatter light_byte is bound.
        self.assertEqual(len(sub_cov.triangles()), 2)
        self.assertEqual(len(sec.lod_vertices), 12)
        self.assertIn(plan.light_byte(sub_cov, 0), {2, 4})


class TestDerivedLampRgbAndGlow(unittest.TestCase):
    """Tests for #783: data-derived opaque Lights RGB (PWL * ClearDay knee) and derived
    Forza-to-DSF emission alpha across all non-headlamp Forza emitting techniques."""

    def test_lamp_glow_scale_all_techniques_and_dsf_slot_overrides(self) -> None:
        # FH1/FM4 default scales match confirmed-static Normal.xml & shaders_v16.fxobj values.
        self.assertAlmostEqual(ls.lamp_glow_scale("indicator_left", {}), 1.0 / ls.DSF_IND_AMBER_LIN, places=6)
        self.assertAlmostEqual(
            ls.lamp_glow_scale("lights_gls_indicator_right", {}), 1.0 / ls.DSF_IND_AMBER_LIN, places=6
        )
        self.assertAlmostEqual(ls.lamp_glow_scale("reverse_light", {}), 1.0 / ls.DSF_REV_WHITE_LIN, places=6)
        self.assertAlmostEqual(
            ls.lamp_glow_scale("lights_gls_reverse_light", {}),
            ls._srgb_to_lin_scalar(0.6) / ls.DSF_REV_WHITE_LIN,
            places=6,
        )
        self.assertAlmostEqual(ls.lamp_glow_scale("slorange", {}), 1.0 / ls.DSF_POS_AMBER_LIN, places=6)
        self.assertAlmostEqual(ls.lamp_glow_scale("slinlorange", {}), 1.0 / ls.DSF_IND_AMBER_LIN, places=6)
        self.assertAlmostEqual(ls.lamp_glow_scale("drlwhite", {}), 1.0 / ls.DSF_POS_WHITE_LIN, places=6)
        self.assertAlmostEqual(ls.lamp_glow_scale("drlinlorange", {}), 1.0 / ls.DSF_DRL_IND_AMBER_LIN, places=6)
        self.assertAlmostEqual(ls.lamp_glow_scale("fogwhite", {}), 0.8 / ls.DSF_FOG_WHITE_LIN, places=6)
        self.assertAlmostEqual(ls.lamp_glow_scale("brkreverse", {}), 1.0 / ls.DSF_REV_WHITE_LIN, places=6)

        # Finalized LampPlan slot overrides: US-spec red indicator promoted to 0x19/RED,
        # brkreverse on red brake entry, and sidelight sharing a 0x1D day-lit headlamp slot.
        self.assertAlmostEqual(
            ls.lamp_glow_scale("indicator_left", {}, dsf_type=0x19, dsf_colour=6),
            1.0 / ls.DSF_BRAKE_RED_LIN,
            places=6,
        )
        self.assertAlmostEqual(
            ls.lamp_glow_scale("brkreverse", {}, dsf_type=0x18, dsf_colour=6),
            1.5 / ls.DSF_BRAKE_RED_LIN,
            places=6,
        )
        self.assertAlmostEqual(
            ls.lamp_glow_scale("slorange", {}, dsf_type=0x1D, dsf_colour=8),
            1.0 / (5.0 * 1.0 * 1.0),
            places=6,
        )

        # Per-car ShaderSettings.xml overrides are linearised via sRGB->linear.
        xml = {"lights_gls_indicator_left": {"indicatorlightcolor": (2.0, 0.5, 0.0, 1.0)}}
        self.assertAlmostEqual(
            ls.lamp_glow_scale("lights_gls_indicator_left", xml),
            ls._srgb_to_lin_scalar(2.0) / ls.DSF_IND_AMBER_LIN,
            places=6,
        )

        # Non-emitting techniques and lenses return None.
        for non_emit in ("lights_gls_noemit", "textured_reflector", "reflector", "head_light", "detail_glass_red"):
            self.assertIsNone(ls.lamp_glow_scale(non_emit, {}))

    def test_derived_lamp_rgb_smooth_across_hue_boundary_and_parity(self) -> None:
        from dsfforza.convert import paint

        # Sweep G across the old r = 1.6 * g (G = 159.375) hue threshold at R=255, B=0.
        gs = np.arange(0, 256, dtype=np.int64)
        rs = np.full_like(gs, 255)
        bs = np.zeros_like(gs)
        batch = dm._derived_lamp_rgb_batch(rs, gs, bs)
        self.assertEqual(batch.shape, (256, 3))

        # Exact parity between vectorized batch and scalar helper across the full sweep + neutrals.
        for g_val in (0, 40, 85, 155, 159, 160, 165, 220, 255):
            self.assertEqual(tuple(int(c) for c in batch[g_val]), dm.derived_lamp_rgb(255, g_val, 0))
        for rgb in ((0, 0, 0), (64, 64, 64), (128, 128, 128), (192, 192, 192), (255, 255, 255), (219, 1, 10)):
            b1 = dm._derived_lamp_rgb_batch(
                np.array([rgb[0]], dtype=np.int64),
                np.array([rgb[1]], dtype=np.int64),
                np.array([rgb[2]], dtype=np.int64),
            )[0]
            self.assertEqual(tuple(int(c) for c in b1), dm.derived_lamp_rgb(*rgb))

        # Strictly smooth across the old 1.6 * g cliff (zero step or discontinuity).
        diffs_r = np.abs(np.diff(batch[140:180, 0].astype(np.int64)))
        diffs_g = np.abs(np.diff(batch[140:180, 1].astype(np.int64)))
        self.assertLessEqual(int(diffs_r.max()), 2)
        self.assertLessEqual(int(diffs_g.max()), 2)
        # Monotonic G across the amber ramp; zero hue-split inversion on R.
        self.assertTrue((np.diff(batch[80:200, 1].astype(np.int64)) >= 0).all())
        self.assertTrue((np.diff(batch[80:200, 0].astype(np.int64)) >= 0).all())

        # Linear chromaticity R:G preserved at BMW M3 E30 indicator colours (255, 85, 0) and (255, 165, 0).
        lut = dm._pwl_lin_lut()
        for r_in, g_in in ((255, 85), (255, 165)):
            ro, go, bo = dm.derived_lamp_rgb(r_in, g_in, 0)
            self.assertEqual(bo, 0)
            r_lin_out = paint.srgb_to_linear(ro / 255.0)
            g_lin_out = paint.srgb_to_linear(go / 255.0)
            self.assertAlmostEqual(g_lin_out / r_lin_out, float(lut[g_in] / lut[r_in]), delta=0.015)

    def test_native_lamp_glow_amber_indicator_reverse_no_hole_and_bucket_isolation(self) -> None:
        from dsfforza.convert import forza_materials as fm
        from dsfforza.convert import lights
        from dsfforza.formats.carbin import Section, SubSection, Vertex

        sw, sh = 32, 16
        # Left half x=[0..8): deep orange (255, 85, 0, 201) [old is_red]
        # Next x=[8..16): bright yellow-orange (255, 165, 0, 201) [old is_amber]
        # Next x=[16..24): white reverse (235, 230, 238, 220)
        # Right x=[24..32): red noemit (164, 0, 0, 194)
        arr = np.zeros((sh, sw, 4), dtype=np.uint8)
        arr[:, 0:8] = [255, 85, 0, 201]
        arr[:, 8:16] = [255, 165, 0, 201]
        arr[:, 16:24] = [235, 230, 238, 220]
        arr[:, 24:32] = [164, 0, 0, 194]
        raw_bytes = bytearray(arr.tobytes())

        class _Atlases:
            def get(self, _fam):
                return (sw, sh, raw_bytes)

        def quad(u0: float, u1: float, z: float) -> list[Vertex]:
            return [
                Vertex((0.0, 0.0, z), (u0, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
                Vertex((0.2, 0.0, z), (u1, 0.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
                Vertex((0.2, 0.2, z), (u1, 1.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
                Vertex((0.0, 0.2, z), (u0, 1.0), (0.0, 0.0), (0.0, 0.0, 1.0), b"\xff\x00\x00\x00"),
            ]

        # Indicator spans both [0..8) and [8..16) across the old r=1.6*g boundary.
        # Front head_light overlaps [0..4) to verify bucket isolation splits a conflicting emitter.
        verts = (
            quad(0.0, 0.5, 2.0)  # 0..3: lights_gls_indicator_left (rear)
            + quad(0.5, 0.75, 2.0)  # 4..7: lights_gls_reverse_light (rear)
            + quad(0.75, 1.0, 2.0)  # 8..11: lights_gls_noemit (rear)
            + quad(0.0, 0.125, -2.0)  # 12..15: head_light (front, overlaps [0..4))
        )
        sub_ind = SubSection("lights_gls_indicator_left", 1, 4, (0.0, 1.0, 0.0, 1.0), [0, 1, 2, 0, 2, 3])
        sub_rev = SubSection("lights_gls_reverse_light", 1, 4, (0.0, 1.0, 0.0, 1.0), [4, 5, 6, 4, 6, 7])
        sub_no = SubSection("lights_gls_noemit", 1, 4, (0.0, 1.0, 0.0, 1.0), [8, 9, 10, 8, 10, 11])
        sub_hd = SubSection("head_light", 1, 4, (0.0, 1.0, 0.0, 1.0), [12, 13, 14, 12, 14, 15])
        sec = Section(
            "glassLTL",
            (0.0, 0.0, 0.0),
            (-1.0, 0.0, -2.0),
            (1.0, 1.0, 2.0),
            lod_vertices=verts,
            subsections=[sub_ind, sub_rev, sub_no, sub_hd],
        )

        t = dm.Texturing(Path(), native_optics=True)
        t.atlases = _Atlases()
        t.families = (fm.LIGHTS, fm.LIGHTS_RAW)
        t._raw_lights_rgba = bytes(raw_bytes)
        for sub in (sub_ind, sub_rev, sub_no, sub_hd):
            t.resolved[(id(sec), id(sub))] = fm.SubMaterial(
                sub.material, fm.TEXTURED, fm.LIGHTS, "textured", (0.0, 1.0, 0.0, 1.0), (0.0, 1.0, 0.0, 1.0)
            )

        # Bucket split separates conflicting lights_gls_indicator_left onto fm.LIGHTS_REAR while
        # keeping head_light protected in _front_lights_uv.
        t._split_conflicting_rear_lights([sec], {1})
        self.assertIsNotNone(t._front_lights_uv)
        self.assertTrue(bool(t._front_lights_uv[8, 2]))
        self.assertEqual(t.resolved[(id(sec), id(sub_ind))].family, fm.LIGHTS_REAR)
        self.assertEqual(t.resolved[(id(sec), id(sub_rev))].family, fm.LIGHTS)

        # Build finalized LampPlan with indicator (0x04/AMBER) and reverse (0x08/WHITE).
        plan = lights.LampPlan()
        k_ind = ("indicator", "L", False, 0)
        k_rev = ("reverse", "L", False, 0)
        l_ind = lights.Lamp("indicator", "L", False, lights.AMBER, light_id=2)
        l_rev = lights.Lamp("reverse", "L", False, lights.WHITE, light_id=4)
        plan.lamps[k_ind] = l_ind
        plan.lamps[k_rev] = l_rev
        plan.slots = [(0, 2, l_ind), (0, 4, l_rev)]
        for k in (0, 1):
            plan.tri_lamp[(id(sub_ind), k)] = k_ind
            plan.tri_lamp[(id(sub_rev), k)] = k_rev

        self.assertTrue(t.set_native_lamp_tris([sec], plan))
        rear_main, rear_splits = t._native_rear_lamp_glow(arr)
        self.assertIsNotNone(rear_main)
        self.assertIn(fm.LIGHTS_REAR, rear_splits)
        ind_glow = rear_splits[fm.LIGHTS_REAR]

        # Uniform derived alpha (~80.4) across BOTH sides of r=1.6*g — zero inverted alpha hole!
        expected_ind = (1.0 / ls.DSF_IND_AMBER_LIN) * (201.0 / 255.0) * 255.0
        np.testing.assert_allclose(ind_glow[8, 4], expected_ind, atol=1e-4)
        np.testing.assert_allclose(ind_glow[8, 12], expected_ind, atol=1e-4)
        # lights_gls_reverse_light uses Normal.xml ReverseLightColor=0.6 (~14.0).
        expected_rev = (ls._srgb_to_lin_scalar(0.6) / ls.DSF_REV_WHITE_LIN) * (220.0 / 255.0) * 255.0
        np.testing.assert_allclose(rear_main[8, 20], expected_rev, atol=1e-4)
        # lights_gls_noemit is explicitly zeroed.
        self.assertEqual(float(rear_main[8, 28]), 0.0)

        # Native RGB conversion eliminates the yellow/brown cliff while legacy native_optics=False keeps it.
        conv_native = t._convert_lights_batch(
            np.array([255, 255, 255, 255], dtype=np.int64),
            np.array([85, 159, 160, 165], dtype=np.int64),
            np.array([0, 0, 0, 0], dtype=np.int64),
            np.array([201, 201, 201, 201], dtype=np.int64),
        )
        self.assertEqual(tuple(int(c) for c in conv_native[0, :3]), dm.derived_lamp_rgb(255, 85, 0))
        self.assertEqual(tuple(int(c) for c in conv_native[3, :3]), dm.derived_lamp_rgb(255, 165, 0))
        # Zero cliff right across r = 1.6 * g (G=159 -> G=160).
        self.assertLessEqual(abs(int(conv_native[2, 0]) - int(conv_native[1, 0])), 1)
        self.assertLess(abs(int(conv_native[3, 0]) - int(conv_native[0, 0])), 25)

        t_leg = dm.Texturing(Path(), native_optics=False)
        conv_leg = t_leg._convert_lights_batch(
            np.array([255, 255], dtype=np.int64),
            np.array([159, 160], dtype=np.int64),
            np.array([0, 0], dtype=np.int64),
            np.array([201, 201], dtype=np.int64),
        )
        # Legacy matched_lamp_texel has a >30-byte cliff across the single G=159 -> 160 step.
        self.assertGreater(int(conv_leg[1, 0]) - int(conv_leg[0, 0]), 30)

    @staticmethod
    def _build_synthetic_front_cover(max_opacity: float, glass_w: float, f_idx: float = 1.65):
        """Build a synthetic front headlight (`head_light` + adjacent unlit `textured_reflector`
        under one `lights_glass` cover) and run `build_cover_emit_maps()`."""
        import tempfile
        from types import SimpleNamespace

        from dsfforza.convert import forza2dsf
        from dsfforza.convert import forza_materials as fm

        def _front_quad(x0: float, x1: float, y0: float, y1: float, z: float, u0: float = 0.0, u1: float = 0.5):
            return [
                SimpleNamespace(position=(x0, y0, z), normal=(0.0, 0.0, -1.0), uv0=(u0, 0.0)),
                SimpleNamespace(position=(x1, y0, z), normal=(0.0, 0.0, -1.0), uv0=(u1, 0.0)),
                SimpleNamespace(position=(x1, y1, z), normal=(0.0, 0.0, -1.0), uv0=(u1, 1.0)),
                SimpleNamespace(position=(x0, y1, z), normal=(0.0, 0.0, -1.0), uv0=(u0, 1.0)),
            ]

        qt = [(0, 2, 1), (0, 3, 2)]
        sub_head = SimpleNamespace(lod=1, material="head_light", triangles=lambda: qt)
        sub_unlit = SimpleNamespace(lod=1, material="textured_reflector", triangles=lambda: qt)
        sub_cov = SimpleNamespace(lod=1, material="lights_glass", triangles=lambda: qt)
        pools = {
            id(sub_head): _front_quad(-0.50, -0.30, 0.35, 0.50, -2.00, 0.0, 0.5),
            id(sub_unlit): _front_quad(-0.70, -0.50, 0.35, 0.50, -2.00, 0.0, 0.5),
            id(sub_cov): _front_quad(-0.70, -0.30, 0.35, 0.50, -2.05, 0.0, 1.0),
        }
        sec = SimpleNamespace(
            name="headlightL", subsections=[sub_head, sub_unlit, sub_cov], vertices_for=lambda s: pools[id(s)]
        )
        w = h = 64
        img = np.full((h, w, 4), 160, dtype=np.uint8)
        img[:, : w // 2, 3], img[:, w // 2 :, 3] = 179, 255
        raw_bytes, place = img.tobytes(), forza2dsf.Placement(0.10, 0.05)
        xml = (
            f"<ShaderSettings><lights_glass>"
            f'<GlassMaxOpacity value="{max_opacity}"/>'
            f'<GlassColor r="0.5" g="0.5" b="0.5" a="{glass_w}"/>'
            f'<FresnelIndex value="{f_idx}"/>'
            f"</lights_glass></ShaderSettings>"
        )
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "fm4" / "TEST_FrontCov_84"
            cdir.mkdir(parents=True)
            (cdir / "ShaderSettings.xml").write_text(xml, encoding="utf-8")
            tex = dm.Texturing(cdir, size=(256, 256), native_optics=True)
            tex.families, tex.src_sizes = (fm.LIGHTS, fm.LIGHTS_RAW), {fm.LIGHTS: (w, h), fm.LIGHTS_RAW: (w, h)}
            tex.atlases = SimpleNamespace(get=lambda _f: (w, h, bytearray(raw_bytes)))
            tex._raw_lights_rgba = raw_bytes
            r_raw = dm.Region(fm.LIGHTS_RAW, (0, 0, w, h))
            r_raw.dst, r_raw.size = (0, 0), (w, h)
            tex.regions, tex.scale = {fm.LIGHTS: [r_raw], fm.LIGHTS_RAW: [r_raw]}, {fm.LIGHTS: 1.0, fm.LIGHTS_RAW: 1.0}
            spec = ls.cover_spec("lights_glass", ls.parse_lamp_settings(cdir))
            tex.optics_cov_specs, tex.optics_cov_map = [spec], {id(sub_cov): 0}
            tex.optics_backing_subs = {id(sub_head): "head_light", id(sub_unlit): "textured_reflector"}
            uv_id = (0.0, 1.0, 0.0, 1.0)
            tex.resolved = {
                (id(sec), id(sub_head)): fm.SubMaterial(
                    "head_light", fm.TEXTURED, fm.LIGHTS_RAW, "textured", uv_id, uv_id
                ),
                (id(sec), id(sub_unlit)): fm.SubMaterial(
                    "textured_reflector", fm.TEXTURED, fm.LIGHTS_RAW, "textured", uv_id, uv_id
                ),
                (id(sec), id(sub_cov)): fm.SubMaterial(
                    "lights_glass", fm.TEXTURED, fm.LIGHTS_RAW, "textured", uv_id, uv_id
                ),
            }
            lb_map = {id(sub_head): 9, id(sub_cov): 9, id(sub_unlit): 0}
            lamps_stub = SimpleNamespace(
                light_byte=lambda s, _k: lb_map[id(s)],
                sub_light_map=lambda s: {0: lb_map[id(s)], 1: lb_map[id(s)]} if lb_map[id(s)] else None,
                lamps={
                    ("head", "L", True, 0): SimpleNamespace(
                        light_id=8, function="head", side="L", front=True, type=0x1D, colour=8
                    )
                },
            )
            return tex.build_native_lamp_bundle([sec], lamps_stub, place=place), spec, place

    def test_front_lamp_cover_emit_map_isolates_unlit_reflectors_and_restores_sqrt_rt(self) -> None:
        """v4 front textured FORZA_LampCover builds ONE 4-channel `front` cross-term emit map
        covering only the lit head_light bowl (leaving adjacent unlit reflectors at 0) and
        reconstructs Forza's exact sqrt-RT blend over unclamped HDR FORZA_LampBacking."""
        import math

        from dsfforza.formats import dds as dds_fmt

        bundle, spec, place = self._build_synthetic_front_cover(max_opacity=0.70, glass_w=0.0)
        self.assertIsNotNone(bundle)
        self.assertEqual(set(bundle.cover_emits), {"front"})
        ce = bundle.cover_emits["front"]
        self.assertEqual(ce.channels.slot_l[0], 9.0)
        self.assertGreater(ce.channels.col0[0], 0.0)

        ew, eh, px = dds_fmt.decode_dds(ce.dds)
        arr = np.frombuffer(bytes(px), np.uint8).reshape(eh, ew, 4).astype(np.float32) / 255.0

        def _sample_ch0(xf: float, yf: float) -> float:
            dx, dy, _ = place.point((xf, yf, -2.05))
            u = int(np.clip((dx * ce.emit_uv[0] + ce.emit_uv[2]) * ew, 0, ew - 1))
            v = int(np.clip((dy * ce.emit_uv[1] + ce.emit_uv[3]) * eh, 0, eh - 1))
            return float(arr[v, u, 3] ** 2)

        # Lit inner bowl gets mask ~ 1.0 in ch0 (A); unlit outer bowl stays 0.0!
        self.assertGreater(_sample_ch0(-0.40, 0.425), 0.90)
        self.assertLess(_sample_ch0(-0.60, 0.425), 0.05)

        n = np.array([[0.0, 0.0, 1.0]], np.float32)
        mat = cr.Material(
            "optics_cover",
            np.full((2, 2, 4), 0.70, np.float32),
            np.zeros(3, np.float32),
            optics=cr.Optics(
                "cover",
                is_textured=True,
                max_opacity=spec.max_opacity,
                f0=spec.f0,
                fresnel_scalar=spec.fresnel_scalar,
                env_dampner=0.0,
                emit_uv=ce.emit_uv,
                emit_max=1.0,
                cover_v4=True,
                cover_slot_l=tuple(float(x) for x in ce.channels.slot_l),
                cover_slot_r=tuple(float(x) for x in ce.channels.slot_r),
                cover_inv_scale=ce.channels.inv_scale,
                cover_col0=ce.channels.col0,
                cover_col0_run=ce.channels.col0_run,
                cover_run_lvl0=ce.channels.run_lvl0,
            ),
            emit_texture=arr,
        )
        p_front_lit = np.array([place.point((-0.40, 0.425, -2.05))], np.float32)
        p_front_unlit = np.array([place.point((-0.60, 0.425, -2.05))], np.float32)
        # 0x1D HEAD_DAYTIME full Headlights = VEH_COLOUR_BOOST * TYPE_SCALE[0x1D] = 50.0 (lvl=1.0);
        # DaytimeRunning = 5.0 (lvl=0.1 -> glow_run = col0_run).
        lc_head = np.array([[50.0, 50.0, 50.0]], np.float32)
        lc_day = np.array([[5.0, 5.0, 5.0]], np.float32)
        lamp_by_byte = {9: 0}
        args = (
            mat,
            n[0],
            n,
            np.array([[0.5, 0.5]], np.float32),
            -n,
            np.array([0.5], np.float32),
            cr.Lighting(),
            np.array([-1], np.int32),
        )
        add_on, through = cr._shade_optics_cover(*args, lc_head, p_front_lit, lamp_by_byte)
        add_day, _ = cr._shade_optics_cover(*args, lc_day, p_front_lit, lamp_by_byte)
        add_off, _ = cr._shade_optics_cover(*args, np.zeros((1, 3), np.float32), p_front_lit, lamp_by_byte)
        add_unlit, _ = cr._shade_optics_cover(*args, lc_head, p_front_unlit, lamp_by_byte)
        # Unlit reflector area gets zero cross-term addition.
        np.testing.assert_allclose(add_unlit, add_off, atol=1e-5)
        # Lit bowl reconstructs Forza's exact sqrt-RT blend for both Headlights (col0) and DaytimeRunning (col0_run).
        a = spec.max_opacity
        c_cov = float(add_off[0, 0]) / (a * a)
        for add_v, b_forza in ((add_on, ce.channels.col0[0]), (add_day, ce.channels.col0_run[0])):
            got_total = float(through[0, 0] * b_forza + add_v[0, 0])
            want_total = (a * math.sqrt(max(c_cov, 0.0)) + (1.0 - a) * math.sqrt(b_forza)) ** 2
            self.assertAlmostEqual(got_total, want_total, places=3)


class TestV4LampBackingAndLampGlass(unittest.TestCase):
    """Unit tests for v4 FORZA_LampBacking (opaque) and FORZA_LampGlass (translucent)."""

    def test_backing_spec_covers_fm4_fh1_two_state_slorange_passive_and_translucent(self) -> None:
        # 1. FM4 tail_light: RGB mask (mask_mode=1), HDR BrakeColor=15.0 (FER_512TR_91 -> 589.66 lin)
        s_512 = ls.backing_spec(
            "tail_light",
            {"tail_light": {"brakecolor": (15.0, 0.0, 0.0, 1.0)}},
            fm4=True,
            dsf_type=0x18,
            dsf_colour=6,
        )
        self.assertEqual(s_512.mask_mode, 1)
        self.assertAlmostEqual(s_512.glow_rgb_lin[0], ls._srgb_to_lin_scalar(15.0), places=2)
        self.assertEqual(s_512.run_lvl, 0.0)
        self.assertAlmostEqual(s_512.inv_slot_scale, 1.0 / ls.DSF_BRAKE_RED_LIN, places=5)

        # 2. FH1 taillight2s: alpha mask (mask_mode=0), two-state TailLightColor -> BrakeColor at run_lvl=0.2
        s_2s = ls.backing_spec("taillight2s", {}, fm4=False, dsf_type=0x18, dsf_colour=6)
        self.assertEqual(s_2s.mask_mode, 0)
        self.assertAlmostEqual(s_2s.run_lvl, 0.2, places=5)
        self.assertAlmostEqual(s_2s.glow_rgb_lin[0], 1.5, places=4)
        self.assertAlmostEqual(s_2s.glow_run_rgb_lin[0], 0.4, places=4)

        # 3. FH1 slorange on a shared red 0x18 slot still emits true Forza amber (not DSF red!)
        s_slo = ls.backing_spec("slorange", {}, fm4=False, dsf_type=0x18, dsf_colour=6)
        self.assertEqual(s_slo.mask_mode, 0)
        self.assertAlmostEqual(s_slo.run_lvl, 0.2, places=5)
        self.assertGreater(s_slo.glow_run_rgb_lin[1], 0.1)  # amber has significant green
        self.assertEqual(s_slo.glow_rgb_lin, s_slo.glow_run_rgb_lin)

        # 4. FH1 drlwhiteswitch turns OFF when indicator blinks (run=white, full=0)
        s_sw = ls.backing_spec("drlwhiteswitch", {}, fm4=False, dsf_type=0x1B, dsf_colour=10)
        self.assertGreater(s_sw.glow_run_rgb_lin[0], 0.5)
        self.assertEqual(s_sw.glow_rgb_lin, (0.0, 0.0, 0.0))

        # 5. FH1 oldhead restores warm halogen tint from .fxobj default
        s_old = ls.backing_spec("oldhead", {}, fm4=False, dsf_type=0x01, dsf_colour=8)
        self.assertGreater(s_old.glow_rgb_lin[0], s_old.glow_rgb_lin[2])

        # 6. Passive reflectors, lights_gls_noemit, and high-beam fullbeam have physically ZERO glow
        for passive in ("textured_reflector", "reflector", "lights_gls_noemit", "fullbeam"):
            sp = ls.backing_spec(passive, {}, fm4=False, dsf_type=0x18, dsf_colour=6)
            self.assertEqual(sp.glow_rgb_lin, (0.0, 0.0, 0.0), passive)
            self.assertEqual(sp.inv_slot_scale, 0.0, passive)

        # 7. FM4 indicator on textured_reflector (dsf_type=0x04) emits uniform amber
        s_fm4_ind = ls.backing_spec("textured_reflector", {}, fm4=True, dsf_type=0x04, dsf_colour=10)
        self.assertEqual(s_fm4_ind.mask_mode, 2)
        self.assertGreater(s_fm4_ind.glow_rgb_lin[0], 0.0)
        self.assertGreater(s_fm4_ind.inv_slot_scale, 0.0)

        # 8. Translucent FH1 lights_gls_taillightst (per-car GlassMaxOpacity=0.8 < 1.0 vs default 1.0 opaque)
        s_lg_op = ls.backing_spec("lights_gls_taillightst", {}, fm4=False, dsf_type=0x18, dsf_colour=6)
        self.assertTrue(s_lg_op.is_lamp_glass)
        self.assertAlmostEqual(s_lg_op.max_opacity, 1.0, places=4)
        s_lg = ls.backing_spec(
            "lights_gls_taillightst",
            {"lights_gls_taillightst": {"glassmaxopacity": 0.8}},
            fm4=False,
            dsf_type=0x18,
            dsf_colour=6,
        )
        self.assertTrue(s_lg.is_lamp_glass)
        self.assertAlmostEqual(s_lg.max_opacity, 0.8, places=4)
        self.assertGreater(s_lg.glow_run_rgb_lin[0], 0.0)

        # 9. Rear cover channel assignment folds L=tail / R=brake_ind into ch0 via per-side slot_l/slot_r
        ch_map = dm.Texturing._assign_cover_channels(
            ["brake", "brake_ind", "indicator", "reverse", "tail"], front=False
        )
        self.assertEqual(ch_map["tail"], 0)
        self.assertEqual(ch_map["brake_ind"], 0)
        self.assertEqual(ch_map["reverse"], 1)
        self.assertEqual(ch_map["indicator"], 2)
        self.assertEqual(ch_map["brake"], 3)
        ch, _ = dm.Texturing._resolve_v4_cover_channels(
            {
                "tail": [(4, "L", s_2s, 1.0)],
                "brake_ind": [(8, "R", s_2s, 1.0)],
                "reverse": [(1, "L", s_2s, 1.0), (5, "R", s_2s, 1.0)],
            },
            ch_map,
        )
        self.assertEqual((ch.slot_l[0], ch.slot_r[0]), (4.0, 8.0))
        self.assertEqual((ch.slot_l[1], ch.slot_r[1]), (1.0, 5.0))

    def test_car_render_backing_and_glass_preserve_hdr_and_two_state(self) -> None:
        """car_render FORZA_LampBacking writes unclamped HDR (> 6) and transitions two-state running->brake."""
        tex = np.full((2, 2, 4), 1.0, np.float32)
        n = np.array([[0.0, 0.0, 1.0]], np.float32)
        ray = np.array([[0.0, 0.0, -1.0]], np.float32)
        light = np.array([0.0, 0.0, 1.0], np.float32)
        uv = np.array([[0.5, 0.5]], np.float32)
        occ = np.array([1.0], np.float32)
        lt = cr.Lighting(key=0.0, ambient=0.0, env=0.0)  # isolate pure emission

        opt_2s = cr.Optics(
            "backing",
            is_fm4=False,
            mask_mode=0,
            glow_color=(20.0, 0.0, 0.0),
            glow_run_color=(2.0, 0.0, 0.0),
            run_lvl=0.2,
            inv_slot_scale=1.0 / ls.DSF_BRAKE_RED_LIN,
        )
        mat = cr.Material("optics_backing", tex, np.zeros(3, np.float32), optics=opt_2s, emissive=True)
        lamp = np.array([0], np.int32)
        # Off -> 0
        c_off = cr._shade_optics_backing(mat, light, n, uv, ray, occ, lt, lamp, np.zeros((1, 3), np.float32))
        self.assertAlmostEqual(float(c_off[0, 0]), 0.0, places=5)
        # Running (lvl = 0.2) -> glow_run_color = 2.0
        c_run = cr._shade_optics_backing(
            mat, light, n, uv, ray, occ, lt, lamp, np.array([[ls.DSF_RUN_RED_LIN, 0.0, 0.0]], np.float32)
        )
        self.assertAlmostEqual(float(c_run[0, 0]), 2.0, places=3)
        # Braking (lvl = 1.0) -> glow_color = 20.0 (unclamped > 6.0!)
        c_brk = cr._shade_optics_backing(
            mat, light, n, uv, ray, occ, lt, lamp, np.array([[ls.DSF_BRAKE_RED_LIN, 0.0, 0.0]], np.float32)
        )
        self.assertAlmostEqual(float(c_brk[0, 0]), 20.0, places=3)

        # Translucent FORZA_LampGlass outputs premultiplied a^2 * rgb and through = (1-a)^2
        opt_lg = cr.Optics(
            "lamp_glass",
            is_fm4=False,
            is_lamp_glass=True,
            mask_mode=0,
            glow_color=(10.0, 0.0, 0.0),
            inv_slot_scale=1.0 / ls.DSF_BRAKE_RED_LIN,
            max_opacity=0.8,
            f0=0.0,
            fresnel_scalar=0.0,
            glass_color=(0.0, 0.0, 0.0, 0.5),
        )
        mat_lg = cr.Material("optics_glass", tex, np.zeros(3, np.float32), optics=opt_lg, emissive=True)
        add_lg, thru_lg = cr._shade_optics_glass(
            mat_lg, light, n, uv, ray, occ, lt, lamp, np.array([[ls.DSF_BRAKE_RED_LIN, 0.0, 0.0]], np.float32)
        )
        # a = min(max(tex.a=1.0, 0.5), 0.8) = 0.8 -> a^2 = 0.64, (1-a)^2 = 0.04
        self.assertAlmostEqual(float(thru_lg[0, 0]), 0.04, places=4)
        self.assertAlmostEqual(float(add_lg[0, 0]), 6.4, places=3)

    def test_upvh_lint_accepts_opaque_backing_and_translucent_lamp_glass(self) -> None:
        stream, ssic = _synthetic_ssic()
        ls.inject_ssic_gpchs(stream, ssic)
        bak_uid = b"\x55\x00\x00\x00\x00\x00\x00\x01"
        gls_uid = b"\x66\x00\x00\x00\x00\x00\x00\x01"
        op_uid = b"\x77\x00\x00\x00\x00\x00\x00\x01"

        def _rs(pname: str, val: int, ptype: int = 11) -> chnk.Entry:
            buf = bytearray(56)
            nb = pname.encode("latin-1")[:31]
            buf[: len(nb)] = nb
            struct.pack_into("<I", buf, 36, val)
            struct.pack_into("<I", buf, 48, ptype)
            return _leaf("MARP", bytes(buf))

        def _maco(name: str, gp_uid: bytes, muid: bytes, *, opaque: bool) -> chnk.Entry:
            marh = bytearray(40)
            struct.pack_into("<I", marh, 0, next(iter(ls.COLOUR_PASSES - ls.DAMAGED_COLOUR_PASSES)))
            marh[16:24] = gp_uid
            marps = [
                _rs("rs_alphablendenable", 0 if opaque else 1),
                _rs("rs_srcblend", ls.RS_BLEND_ONE),
                _rs("rs_destblend", ls.RS_BLEND_ZERO if opaque else ls.RS_BLEND_INVSRCALPHA),
                _rs("rs_blendfunction", ls.RS_BLENDOP_ADD),
                _rs("rs_cullmode", ls.RS_CULL_CW),
                _rs("rs_zwriteenable", 1 if opaque else 0),
                _rs("SortMode", 0 if opaque else 1, ptype=10),
                _leaf("MARP", ls.marp_tex("g_texDecalNormalMap", ls.SHARED_DECAL_NORMAL_UID)),
                _leaf("MARP", ls.marp_float("g_fDamageEnabled", 0.0)),
            ]
            return _container(
                "MACO",
                [
                    _leaf("MAHE", muid + bytes(8)),
                    _leaf("MATX", name.encode() + b"\0"),
                    _container("MARC", [_leaf("MARH", bytes(marh)), *marps]),
                ],
            )

        m_bak = _maco("R:\\FORZA_LampBacking_Full_0.matxml", ls.UID_LAMP_BACKING_FULL, bak_uid, opaque=True)
        m_gls = _maco("R:\\FORZA_LampGlass_Full_0.matxml", ls.UID_LAMP_GLASS_FULL, gls_uid, opaque=False)

        subs = [(gls_uid, 0, 7), (bak_uid, 3, 5), (op_uid, 6, 0)]
        n = len(subs)
        lod_off, uid_off = 0x70, 0x80
        ext_off = uid_off + n * 8
        buf = bytearray(ext_off + n * 4)
        struct.pack_into("<I", buf, 0, 1)
        struct.pack_into("<II", buf, 0x10 + 0x48, 1, lod_off)
        struct.pack_into("<4I", buf, lod_off, 4, n, uid_off, ext_off)
        sbmcs = []
        for i, (muid, fi, fl) in enumerate(subs):
            suid = struct.pack("<Q", i + 1)
            struct.pack_into("<8s", buf, uid_off + i * 8, suid)
            struct.pack_into("<I", buf, ext_off + i * 4, fl)
            sbbh = bytearray(0x40)
            sbbh[0:8], sbbh[8:16], sbbh[16:24], sbbh[0x30:0x38] = suid, muid, b"\xaa" * 8, b"\xbb" * 8
            struct.pack_into("<II", sbbh, 0x38, fi, 3)
            sbmcs.append(_container("SBMC", [_leaf("SBBH", bytes(sbbh))]))
        vehc = _container("VEHC", [_container("MDXN", [_container("DRSP", [m_bak, m_gls, *sbmcs])])])
        rows: list[tuple[bool, str]] = []
        upvh._lint_lamp_optics(
            upvh.LintContext(stream, [ssic]), {0: vehc}, {0: bytes(buf)}, lambda ok, msg: rows.append((ok, msg))
        )
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(ok for ok, _ in rows), rows)


if __name__ == "__main__":
    unittest.main()
