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
from dsfforza.convert.forza2dsf import entry as f2d_entry
from dsfforza.formats import chnk, upvh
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

    def test_all_five_fxb_blobs_exist_and_have_fx_2_0_magic(self) -> None:
        for name in ls.SHADER_UIDS:
            blob = ls.load_gpus(name)
            self.assertGreater(len(blob), 256, name)
            self.assertEqual(struct.unpack_from("<I", blob, 0)[0], 0xFEFF0901, f"{name}: bad fx_2_0 magic")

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
        self.assertEqual(cov.spec_intensity, 0.0)

        cov_tex = ls.cover_spec("lights_glass", {})
        self.assertTrue(cov_tex.is_textured)
        self.assertAlmostEqual(cov_tex.spec_power, 128.0, places=2)
        self.assertAlmostEqual(cov_tex.spec_intensity, 0.04, places=4)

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
        self.assertEqual(added1, 5)
        drsp0 = ssic.children[0].children[0]
        drsp4 = ssic.children[0].children[4]
        mdid = drsp4.children[0].payload
        self.assertEqual(len(drsp0.children), 5)
        self.assertEqual(len(mdid), 6 * 8)  # 1 original + 5 custom
        uids = {mdid[i : i + 8] for i in range(0, len(mdid), 8)}
        self.assertTrue(uids >= ls.ALL_GPCH_UIDS)

        added2 = ls.inject_ssic_gpchs(stream, ssic)
        self.assertEqual(added2, 0)
        self.assertEqual(len(drsp0.children), 5)
        self.assertEqual(len(drsp4.children[0].payload), 6 * 8)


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


class TestUpvhOpticsLint(unittest.TestCase):
    def _make_maco(self, name: str, gp_uid: bytes, zwrite: int = 0) -> chnk.Entry:
        def rs(pname: str, val: int, ptype: int = 11) -> chnk.Entry:
            buf = bytearray(56)
            nb = pname.encode("latin-1")[:31]
            buf[: len(nb)] = nb
            struct.pack_into("<I", buf, 36, val)
            struct.pack_into("<I", buf, 48, ptype)
            return _leaf("MARP", bytes(buf))

        matx = _leaf("MATX", name.encode("latin-1") + b"\0")
        marh_data = bytearray(40)
        struct.pack_into("<I", marh_data, 0, next(iter(ls.COLOUR_PASSES)))
        marh_data[16:24] = gp_uid
        marh = _leaf("MARH", bytes(marh_data))
        marps = [
            rs("rs_alphablendenable", 1),
            rs("rs_srcblend", ls.RS_BLEND_DESTCOLOR),
            rs("rs_destblend", ls.RS_BLEND_ZERO),
            rs("rs_cullmode", ls.RS_CULL_CW),
            rs("rs_zwriteenable", zwrite),
            rs("SortMode", 1, ptype=10),
        ]
        marc = _container("MARC", [marh, *marps])
        return _container("MACO", [matx, marc])

    def test_lint_lamp_optics_pass_and_failures(self) -> None:
        stream, ssic = _synthetic_ssic()
        ls.inject_ssic_gpchs(stream, ssic)

        def run_lint(maco: chnk.Entry, flags: list[int]) -> list[tuple[bool, str]]:
            vehc = _container("VEHC", [_container("MDXN", [_container("DRSP", [maco])])])
            n = len(flags)
            lod_off = 0x70
            uid_off = 0x80
            ext_off = uid_off + n * 8
            buf = bytearray(ext_off + n * 4)
            struct.pack_into("<I", buf, 0, 1)
            struct.pack_into("<II", buf, 0x10 + 0x48, 1, lod_off)
            struct.pack_into("<4I", buf, lod_off, 4, n, uid_off, ext_off)
            for i, fl in enumerate(flags):
                struct.pack_into("<Q", buf, uid_off + i * 8, i + 1)
                struct.pack_into("<I", buf, ext_off + i * 4, fl)
            ctx = upvh.LintContext(stream, [ssic])
            rows: list[tuple[bool, str]] = []
            upvh._lint_lamp_optics(ctx, {0: vehc}, {0: bytes(buf)}, lambda ok, msg: rows.append((ok, msg)))
            return rows

        mul_uid = ls.SHADER_UIDS["FORZA_LensMultiply"]
        ok_rows = run_lint(self._make_maco("R:\\FORZA_LensMultiply_0.matxml", mul_uid, zwrite=0), [7, 7, 0])
        self.assertEqual(len(ok_rows), 3)
        self.assertTrue(all(ok for ok, _ in ok_rows), ok_rows)

        bad_gpch = run_lint(
            self._make_maco("R:\\FORZA_LensMultiply_0.matxml", b"\xde\xad\xbe\xef\x00\x00\x00\x00"), [7, 0]
        )
        self.assertFalse(bad_gpch[0][0])

        bad_rs = run_lint(self._make_maco("R:\\FORZA_LensMultiply_0.matxml", mul_uid, zwrite=1), [7, 0])
        self.assertFalse(bad_rs[1][0])

        bad_ord = run_lint(self._make_maco("R:\\FORZA_LensMultiply_0.matxml", mul_uid), [0, 7])
        self.assertFalse(bad_ord[2][0])

        bad_t = run_lint(self._make_maco("R:\\FORZA_LensMultiply_0.matxml", mul_uid), [7] * 16 + [0])
        self.assertFalse(bad_t[2][0])


if __name__ == "__main__":
    unittest.main()
