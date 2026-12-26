"""Offline unit tests for Issue #974 Part B: FORZA_WheelRim & FORZA_WheelBlur GPCH shaders,
rim-conditioned rotational blur physics, sRGB spoke coverage alpha, live HDR spherical env-map
reflection/specular conservation, fading sharp rims (s9.byte3 = 0), and upvh lint validation."""

from __future__ import annotations

import io
import struct
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from dsfforza.convert import dsf_materials as dm
from dsfforza.convert import forza2dsf
from dsfforza.convert import forza_materials as fm
from dsfforza.convert import lamp_shaders as ls
from dsfforza.convert import wheel_shaders as ws
from dsfforza.convert.dsf_common import SPOKE_DISC, WHEEL_BLUR_SHARED, WHEEL_BLUR_SHARED_LOD1
from dsfforza.formats import carbin, upvh
from dsfforza.formats.chnk import Entry
from dsfforza.game import car_render as cr

IDENTITY_UV = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 1.0)


def _e(tag: str, payload: bytes | None = None, children: list[Entry] | None = None) -> Entry:
    return Entry(tag, 0, len(payload or b""), 1, 2, None, children=children, payload=payload)


def _template_maco(uid: bytes, gpch_uid: bytes) -> Entry:
    """Minimal stride-20 template MACO with a colour pass + depth pass."""
    marh_col = struct.pack("<10I", 0x4E7019C2, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    marh_col = marh_col[:16] + gpch_uid + marh_col[24:]
    marh_dep = struct.pack("<10I", 0xC41D2DA4, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    marh_dep = marh_dep[:16] + bytes.fromhex("51eabcff64000000") + marh_dep[24:]
    return _e(
        "MACO",
        children=[
            _e("MAHE", payload=uid + bytes(8)),
            _e("MATX", payload=b"GLOBAL_Wheel_Blur.matxml\0"),
            _e(
                "MARC",
                children=[
                    _e("MARH", payload=marh_col),
                    _e(
                        "MARP",
                        payload=b"g_texDiffuseMap".ljust(32, b"\0")
                        + dm.SPOKE_DISC_TEXTURE.ljust(16, b"\0")
                        + struct.pack("<I", 9),
                    ),
                ],
            ),
            _e(
                "MARC",
                children=[
                    _e("MARH", payload=marh_dep),
                    _e(
                        "MARP",
                        payload=b"rs_cullmode".ljust(32, b"\0")
                        + struct.pack("<IIII", 0, 1, 0, 0)
                        + struct.pack("<I", 11),
                    ),
                ],
            ),
        ],
    )


class TestWheelShaderGpchs(unittest.TestCase):
    def test_gpvd_matches_stride20_wheel_layout(self) -> None:
        n_el = struct.unpack_from("<I", ws.GPVD_WHEEL20, 0)[0]
        self.assertEqual(n_el, 4)
        elems = [struct.unpack_from("<4I", ws.GPVD_WHEEL20, 4 + 16 * i) for i in range(n_el)]
        self.assertEqual(
            elems,
            [
                (0, 4, 1, 0x1C27938A),  # POSITION (short4 / 4096)
                (8, 2, 8, 0x90DEEC72),  # TEXCOORD0 (half2 UV0)
                (9, 4, 2, 0x7C473A57),  # TEXCOORD1 (ubyte4 s9)
                (5, 4, 6, 0xC0384D2E),  # NORMAL (ubyte4n spherical s5)
            ],
        )

    def test_wheel_gpchs_present_in_manifest_and_gpch_entries(self) -> None:
        entries = ls.build_gpch_entries()
        for name, uid in ws.UIDS.items():
            self.assertIn(name, entries)
            got_uid, gpch = entries[name]
            self.assertEqual(got_uid, uid)
            self.assertEqual(gpch.children[1].payload, ws.GPVD_WHEEL20)
            gppm = gpch.children[2].payload
            count = struct.unpack_from("<4I", gppm, 0)[2]
            names = {
                gppm[16 + i * 64 + 36 : 16 + i * 64 + 64].split(b"\0", 1)[0].decode("latin-1") for i in range(count)
            }
            self.assertIn("g_v4PerPanelData", names, name)
            self.assertIn("g_samDiffuseMap", names, name)
            self.assertIn("g_samSphericalEnvMap", names, name)
            self.assertNotIn("g_samCubeMap", names, name)
            if "LOD1" in name:
                self.assertIn("g_sPSSM", names, name)
            else:
                self.assertNotIn("g_sPSSM", names, name)
            if "Blur" in name:
                self.assertIn("g_vec4WheelBlurColour", names, name)
            else:
                self.assertIn("g_hSpecAlphaMask", names, name)

    def test_wheel_rim_and_blur_maco_states(self) -> None:
        tmpl = _template_maco(WHEEL_BLUR_SHARED, bytes.fromhex("b0c89fd464000000"))
        drsp = _e("DRSP", children=[_e("TEXC"), _e("SBMC")])
        spec = dm.WheelRimSpec(0.05, 32.0, 0.4, 5.0, 0.1, 0.0)
        dm.add_wheel_rims(None, drsp, tmpl, b"T" * 8, [spec], b"RRRR", lod1=False)
        blur_uid = b"B" * 8
        dm.blur_disc_material(
            None,
            drsp,
            tmpl,
            b"T" * 8,
            blur_uid,
            params={
                "g_hSpecularIntensity": 0.04,
                "g_hSpecularPower": 24.0,
                "g_hReflectionAmount": 0.8,
                "g_hFresnelPower": 5.0,
                "g_hReflectionFresnelBias": 0.05,
                "g_fCubemapFresnelMin": 0.2,
            },
            lod1=True,
        )
        # Validate both MACOs through upvh._check_wheel_maco
        gpch_uids = set(ws.UIDS.values())
        rim_maco = drsp.children[1]
        blur_maco = drsp.children[2]
        miss_r, bad_r = upvh._check_wheel_maco(None, 0, "FORZA_WheelRim_0", "wheel_rim", rim_maco, gpch_uids, gpch_uids)
        self.assertEqual((miss_r, bad_r), ([], []))
        miss_b, bad_b = upvh._check_wheel_maco(
            None, 2, "FORZA_WheelBlur", "wheel_blur", blur_maco, gpch_uids, gpch_uids
        )
        self.assertEqual((miss_b, bad_b), ([], []))
        # Verify exact float MARP values
        got_rim = dm.material_params(None, rim_maco)
        self.assertAlmostEqual(got_rim["g_hSpecularIntensity"], 0.05, places=5)
        self.assertAlmostEqual(got_rim["g_hFresnelPower"], 5.0, places=5)
        self.assertAlmostEqual(got_rim["g_hSpecAlphaMask"], 0.0, places=5)
        got_blur = dm.material_params(None, blur_maco)
        self.assertAlmostEqual(got_blur["g_hSpecularIntensity"], 0.04, places=5)
        self.assertAlmostEqual(got_blur["g_hReflectionAmount"], 0.8, places=5)


class TestWheelBlurHdrPhysics(unittest.TestCase):
    def test_fit_disc_fresnel_schlick_recovers_exact_candidates(self) -> None:
        mu = dm._BLUR_MU
        # Schlick p=5 painted rim
        target5 = 0.35 * np.maximum(0.2, (1.0 - mu) ** 5 + 0.12)
        a, f_min, bias, p = dm._fit_disc_fresnel_schlick(target5)
        self.assertEqual(p, 5.0)
        self.assertAlmostEqual(a, 0.35, places=3)
        self.assertAlmostEqual(f_min, 0.2, places=3)
        self.assertAlmostEqual(bias, 0.12, places=3)

        # Chrome p=16 flat
        target_ch = np.full_like(mu, 0.85)
        a, f_min, bias, p = dm._fit_disc_fresnel_schlick(target_ch)
        self.assertAlmostEqual(a, 0.85, places=5)
        self.assertAlmostEqual(f_min, 1.0, places=5)

        # GLOBAL_Tyre p=1
        target1 = 0.5 * np.maximum(0.2, 1.0 - mu)
        a, f_min, bias, p = dm._fit_disc_fresnel_schlick(target1)
        self.assertEqual(p, 1.0)
        self.assertAlmostEqual(a, 0.5, places=3)
        self.assertAlmostEqual(f_min, 0.2, places=3)
        self.assertAlmostEqual(bias, 0.0, places=3)

    def test_wheel_blur_gloss_hdr_chrome_zero_spec_and_painted_conservation(self) -> None:
        rr = np.linspace(0.02, 0.20, 32)
        cov = np.where(rr < 0.08, 1.0, 0.4)
        w_r = (rr * cov) / (rr * cov).sum()
        mu, w_mu = dm._BLUR_MU, dm._BLUR_W_MU

        # 1. Pure chrome rim: exact 0 specular intensity, exact HDR reflection conservation
        refl_ch = np.where(rr < 0.08, 0.6, 0.9)[:, None] * np.ones((1, len(mu)))
        green, alpha, params = dm.wheel_blur_gloss_hdr(rr, np.zeros(len(rr)), np.zeros(len(rr)), refl_ch, cov=cov)
        self.assertEqual(params["g_hSpecularIntensity"], 0.0)
        np.testing.assert_allclose(alpha, 0.0)
        self.assertAlmostEqual(float(green.max()), 1.0, places=5)
        g_q = dm._srgb_decode(np.rint(dm._srgb_encode(green) * 255.0) / 255.0)
        fres = np.maximum(
            params["g_fCubemapFresnelMin"], (1.0 - mu) ** params["g_hFresnelPower"] + params["g_hReflectionFresnelBias"]
        )
        disc_refl = float((g_q @ w_r) * params["g_hReflectionAmount"] * (fres @ w_mu))
        rim_refl = float((refl_ch @ w_mu) @ w_r)
        self.assertAlmostEqual(disc_refl, rim_refl, places=4)

        # 2. Painted GlossMaterial rim: both specular flux and reflection conserved independently
        spec_i = np.where(rr < 0.08, 0.06, 0.03)
        spec_e = spec_i / 21.0
        fres5 = np.maximum(0.2, (1.0 - mu) ** 5 + 0.1)
        refl5 = (0.4 * np.where(rr < 0.08, 0.5, 1.0))[:, None] * fres5[None, :]
        green2, alpha2, params2 = dm.wheel_blur_gloss_hdr(rr, spec_i, spec_e, refl5, cov=cov)
        self.assertAlmostEqual(params2["g_hSpecularPower"], 20.0, places=3)
        a_q = np.rint(alpha2 * 255.0) / 255.0
        disc_spec_e = float((a_q @ w_r) * params2["g_hSpecularIntensity"] / (params2["g_hSpecularPower"] + 1.0))
        self.assertAlmostEqual(disc_spec_e, float(spec_e @ w_r), places=5)
        g_q2 = dm._srgb_decode(np.rint(dm._srgb_encode(green2) * 255.0) / 255.0)
        fres2 = np.maximum(
            params2["g_fCubemapFresnelMin"],
            (1.0 - mu) ** params2["g_hFresnelPower"] + params2["g_hReflectionFresnelBias"],
        )
        disc_refl2 = float((g_q2 @ w_r) * params2["g_hReflectionAmount"] * (fres2 @ w_mu))
        self.assertAlmostEqual(disc_refl2, float((refl5 @ w_mu) @ w_r), places=4)

    def test_wheel_blur_ramp_srgb_cov_and_linear_alpha(self) -> None:
        rr = np.array([0.05, 0.15])
        mean = np.array([[0.5, 0.5, 0.5], [0.5, 0.5, 0.5]])
        green = np.array([0.25, 1.0])
        cov = np.array([1.0, 0.25])
        alpha = np.array([0.5, 1.0])
        out, tint = dm.wheel_blur_ramp(np.array([[0.05, 0.15]]), rr, mean, green, cov=cov, alpha=alpha)
        self.assertEqual(tint, (1.0, 1.0, 1.0))
        # Blue decodes from sRGB back to exact linear cov (1.0 -> 255, 0.25 -> ~137)
        self.assertEqual(out[2], 255)
        self.assertAlmostEqual(float(dm._srgb_decode(np.array(out[6] / 255.0))), 0.25, places=2)
        # Alpha is linear (never sRGB-encoded): 0.5 -> 128, 1.0 -> 255
        self.assertEqual(out[3], 128)
        self.assertEqual(out[7], 255)


class TestFadingSharpRimS9(unittest.TestCase):
    def test_sharp_rim_gets_fade_out_s9_and_tyre_rotor_stay_opaque(self) -> None:
        verts = [
            carbin.Vertex((-0.10, 0.0, 0.0), (0.5, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.10, 0.2, 0.0), (0.7, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.10, 0.0, 0.2), (0.5, 0.7), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.05, 0.0, 0.0), (0.5, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.05, 0.15, 0.0), (0.5, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.05, 0.0, 0.15), (0.5, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.10, 0.22, 0.0), (0.0, 0.0), (0.0, 0.0), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.10, 0.30, 0.0), (0.0, 0.0), (0.0, 0.0), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.10, 0.26, 0.1), (0.0, 0.0), (0.0, 0.0), (-1.0, 0.0, 0.0)),
        ]
        wheel = carbin.Section(
            "wheel",
            (0.0, 0.0, 0.0),
            (-0.1, -0.3, -0.3),
            (0.1, 0.3, 0.3),
            verts,
            [],
            [
                carbin.SubSection("rim", 1, 4, IDENTITY_UV, [0, 1, 2]),
                carbin.SubSection(forza2dsf.ROTOR_DISC, 1, 4, IDENTITY_UV, [3, 4, 5]),
                carbin.SubSection("tire", 1, 4, IDENTITY_UV, [6, 7, 8]),
            ],
            3,
        )
        disc = forza2dsf.wheel_blur_section([wheel], {1})
        assert disc is not None

        # Fake Texturing with wheel_blur_enabled=True and no wheel.xds -> rim routes to GLOBAL_Wheel_Blur
        class FakeTex:
            wheel_blur_enabled = True
            paint_uv = (0.0, 0.0)

            def material(self, _s, _u):
                return "tyre"

            def wheel_albedo(self, _s, _u):
                return None

            def triangle_uvs(self, _s, _u, _k, raw):
                return raw, None

            def sub_uv_fn(self, section, sub):
                return lambda k, raw: self.triangle_uvs(section, sub, k, raw)

            def sub_uv_batch(self, _s, _u, _k_arr, _raw):
                return None, None, None, (None,)

        binding = dm.Binding(FakeTex(), dm.Installed({}, b"T" * 8, {}))
        builder = forza2dsf.Builder(b"\x01\x02\x03\x04")
        subs = forza2dsf.add_geometry(
            builder, [wheel, disc], 1, forza2dsf.Placement(0.0, 0.0), wheel=True, textures=binding
        )
        by_mat = {s.material: s for s in subs}
        self.assertIn(WHEEL_BLUR_SHARED, by_mat)
        self.assertIn(SPOKE_DISC, by_mat)
        self.assertIn(forza2dsf.TYRE, by_mat)

        def s9_bytes(sub):
            buf = builder.buffers[sub.stride]
            idxs = set(builder.indices[sub.first_index : sub.first_index + sub.index_count])
            return {
                bytes(buf[(sub.base_vertex + i) * sub.stride + 12 : (sub.base_vertex + i) * sub.stride + 16])
                for i in idxs
            }

        self.assertEqual(s9_bytes(by_mat[WHEEL_BLUR_SHARED]), {forza2dsf.WHEEL_BLUR_FADE_OUT})
        self.assertEqual(s9_bytes(by_mat[SPOKE_DISC]), {bytes((0, 0, 0, 2))})
        self.assertEqual(s9_bytes(by_mat[forza2dsf.TYRE]), {bytes((0, 0, 0, 1))})

    def test_car_render_physical_parity_for_wheel_rim_and_wheel_blur(self) -> None:
        m_gloss = cr.Material("wheel", None, np.ones(3, np.float32))
        cr._physical(
            m_gloss,
            b"R" * 8,
            {
                "path": "FORZA_WheelRim_0.matxml",
                "floats": {
                    "g_hSpecularIntensity": 0.05,
                    "g_hSpecularPower": 32.0,
                    "g_hReflectionAmount": 0.6,
                    "g_hFresnelPower": 5.0,
                    "g_hReflectionFresnelBias": 0.1,
                    "g_hSpecAlphaMask": 0.0,
                },
            },
            "forza_wheelrim_0.matxml",
            lambda _u: (None, False),
        )
        self.assertEqual(m_gloss.program, "gloss")
        self.assertAlmostEqual(m_gloss.shading.reflect, 0.6, places=5)
        self.assertAlmostEqual(m_gloss.shading.power, 32.0, places=5)

        m_ch = cr.Material("wheel", None, np.ones(3, np.float32))
        cr._physical(
            m_ch,
            b"C" * 8,
            {"path": "FORZA_WheelRim_1.matxml", "floats": {"g_hSpecAlphaMask": 1.0}},
            "forza_wheelrim_1.matxml",
            lambda _u: (None, False),
        )
        self.assertEqual(m_ch.program, "chassis")

        m_shared = cr.Material("wheel", None, np.ones(3, np.float32))
        cr._physical(
            m_shared,
            WHEEL_BLUR_SHARED_LOD1,
            {"path": "GLOBAL_Wheel_Blur_LOD1"},
            "global_wheel_blur_lod1",
            lambda _u: (None, False),
        )
        self.assertEqual(m_shared.program, "tyre")
        self.assertAlmostEqual(m_shared.shading.reflect, 1.0, places=5)

    def test_wheel_rim_uid_namespaces_disjoint_from_all_other_gloss_uid_namespaces(self) -> None:
        """All gloss_uid XOR bytes must be distinct mod 0x7F (gloss_uid masks prefix[3] & 0x7F)."""
        other_xors = {
            0x3C,  # gloss full
            0xC3,  # gloss ext
            0x5B,  # blur full
            0xB5,  # blur ext
            0x7D,  # optics mul/refl/cov full
            0xD7,  # optics mul/refl/cov ext
            0xE2,  # backing full
            0xEA,  # backing ext
            0xE3,  # lamp glass full
            0xEB,  # lamp glass ext
            0xE7,  # cover emit map
            0x71,  # decals
            0x72,
            0x73,
            0x2B,  # cockpit interior
        }
        wheel_rim_xors = {0x4A, 0x4B}
        other_mod = {x & 0x7F for x in other_xors}
        rim_mod = {x & 0x7F for x in wheel_rim_xors}
        self.assertEqual(len(rim_mod), 2)
        self.assertTrue(rim_mod.isdisjoint(other_mod))

    def test_upvh_check_optics_lod_accepts_mixed_shared_and_custom_wheel_materials(self) -> None:
        """Tiling-rim cars (e.g. POR_Cayenne_12) mix GLOBAL_Wheel_Blur(_LOD1) with FORZA_WheelRim
        and FORZA_WheelBlur; _check_optics_lod must recognize shared wheel UIDs rather than
        treating them as 'glass'."""
        from dsfforza.convert.dsf_common import SPOKE_DISC_LOD1

        rim_uid = b"R" * 8
        blur_uid = b"B" * 8
        uid_role = {rim_uid: "wheel_rim", blur_uid: "wheel_blur"}
        sub_ids = [bytes([i]) * 8 for i in range(1, 5)]
        dummy_sl = (b"V" * 8, b"I" * 8, 0, 3, 0)
        # Sharp custom rim + shared sharp rim before custom blur disc passes order check.
        sub_by_uid = {
            sub_ids[0]: (rim_uid, dummy_sl),
            sub_ids[1]: (WHEEL_BLUR_SHARED_LOD1, dummy_sl),
            sub_ids[2]: (blur_uid, dummy_sl),
        }
        modl = b"".join(sub_ids[:3])
        self.assertEqual(upvh._check_optics_lod(2, 4, 2, 3, 0, [7, 7, 7], modl, uid_role, sub_by_uid), [])
        # Sharp custom rim before shared SpokeDisc passes order check.
        sub_shared_disc = {
            sub_ids[0]: (rim_uid, dummy_sl),
            sub_ids[1]: (SPOKE_DISC_LOD1, dummy_sl),
        }
        self.assertEqual(
            upvh._check_optics_lod(2, 4, 2, 2, 0, [7, 7], b"".join(sub_ids[:2]), uid_role, sub_shared_disc), []
        )
        # Blur disc before shared sharp rim fails order check.
        bad = upvh._check_optics_lod(2, 4, 2, 2, 0, [7, 7], sub_ids[2] + sub_ids[1], uid_role, sub_by_uid)
        self.assertTrue(any("out of order" in msg for msg in bad), bad)

    def test_upvh_check_wheel_maco_rejects_bad_blend_states(self) -> None:
        """_check_wheel_maco must verify rs_srcblend, rs_destblend, rs_blendfunction, and rs_cullmode."""
        tmpl = _template_maco(WHEEL_BLUR_SHARED, bytes.fromhex("b0c89fd464000000"))
        drsp = _e("DRSP", children=[_e("TEXC"), _e("SBMC")])
        spec = dm.WheelRimSpec(0.05, 32.0, 0.4, 5.0, 0.1, 0.0)
        dm.add_wheel_rims(None, drsp, tmpl, b"T" * 8, [spec], b"RRRR", lod1=False)
        maco = drsp.children[1]
        gpch_uids = set(ws.UIDS.values())
        # Corrupt rs_srcblend on the colour MARC
        for marc in maco.children:
            if marc.tag == "MARC":
                for p in marc.children:
                    if p.tag == "MARP" and p.payload[:11] == b"rs_srcblend":
                        p.payload = p.payload[:36] + struct.pack("<I", ls.RS_BLEND_ONE) + p.payload[40:]
        _, bad = upvh._check_wheel_maco(None, 0, "FORZA_WheelRim_0", "wheel_rim", maco, gpch_uids, gpch_uids)
        self.assertTrue(bad, "expected corrupted rs_srcblend to fail _check_wheel_maco")

    def test_no_wheel_blur_emits_no_wheel_shaders_and_keeps_opaque_rims(self) -> None:
        """With wheel_blur=False (--no-wheel-blur), no FORZA_Wheel* MACOs or wheel blur atlas
        slots are emitted, rims stay on opaque GlossMaterial/Chassis/Tyre, and dsfcar does not
        require archive.wheel_shaders_v1."""
        from dsfforza.build import dsfcar

        picture = bytearray(bytes((120, 120, 120, 255)) * (64 * 64))
        wheel_tex = bytearray(bytes((200, 200, 200, 0)) * (32 * 32))
        atlases = {
            fm.WHEEL: (32, 32, wheel_tex),
            fm.WHEEL_BLUR: (64, 64, picture),
            fm.NODAMAGE: (16, 16, bytearray(16 * 16 * 4)),
            fm.LIGHTS: (16, 16, bytearray(16 * 16 * 4)),
        }

        class FakeAtlases:
            def __init__(self, _car_dir, *, lod0: bool = False):
                _ = lod0

            def get(self, family):
                return atlases[family]

        verts = [
            carbin.Vertex((-0.10, 0.0, 0.0), (0.5, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.10, 0.2, 0.0), (0.7, 0.5), (0.5, 0.5), (-1.0, 0.0, 0.0)),
            carbin.Vertex((-0.10, 0.0, 0.2), (0.5, 0.7), (0.5, 0.5), (-1.0, 0.0, 0.0)),
        ]
        wheel = carbin.Section(
            "wheel",
            (0.0, 0.0, 0.0),
            (-0.1, -0.3, -0.3),
            (0.1, 0.3, 0.3),
            verts,
            [],
            [carbin.SubSection("rim", 1, 4, IDENTITY_UV, [0, 1, 2])],
            3,
        )
        with (
            mock.patch.object(fm, "AtlasCache", FakeAtlases),
            mock.patch.object(dm.Texturing, "_has", lambda _self, f: f in atlases),
        ):
            t = dm.Texturing(Path())
            t.plan([], {1}, wheels=([wheel], {1}), wheel_blur=False)
        self.assertFalse(t.wheel_blur_enabled)
        self.assertEqual(t.wheel_rim_specs, [])
        self.assertNotIn(fm.WHEEL_BLUR, t.families)
        self.assertFalse(t.material(wheel, wheel.subsections[0]).startswith(dm.WHEEL_RIM_PREFIX))
        # Verify off-atlas rim also stays on GLOBAL_Tyre (not GLOBAL_Wheel_Blur) when wheel_blur=False
        off_rim = carbin.SubSection("rim", 1, 4, IDENTITY_UV, [0, 1, 2])
        binding = dm.Binding(t, dm.Installed({}, b"T" * 8, {}))
        self.assertEqual(forza2dsf.wheel_material(binding, wheel, off_rim, forza2dsf.SHARED), forza2dsf.TYRE)
        # Verify shader_requirements includes archive.wheel_shaders_v1 iff a FORZA_Wheel* GPCH is present
        from dsfforza.formats import chnk as chnk_mod

        def _car_sp(gp_uid: bytes) -> bytes:
            marh = bytearray(40)
            struct.pack_into("<I", marh, 0, next(iter(ls.COLOUR_PASSES)))
            marh[16:24] = gp_uid
            maco = _e("MACO", children=[_e("MARC", children=[_e("MARH", payload=bytes(marh))])])
            vehc = _e("VEHC", children=[_e("MDXN", children=[_e("DRSP", children=[maco])])])
            out = io.BytesIO()
            chnk_mod.write_chunk(out, None, [vehc])
            return out.getvalue()

        self.assertNotIn(ws.CAPABILITY, dsfcar.shader_requirements(_car_sp(b"\x11" * 8)))
        self.assertIn(ws.CAPABILITY, dsfcar.shader_requirements(_car_sp(ws.UIDS[ws.RIM_FULL])))


if __name__ == "__main__":
    unittest.main()
