"""Unit tests for FORZA_CockpitEmboss_LOD1 (#1313 Cat 1): GPCH/GPPM/header parity,
dsfcar capability gating, FH4->DSF handedness derivation, and car_render shading."""

from __future__ import annotations

import io
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np
from tests.test_dsfcar import vehc as make_vehc

from dsfforza import REPO
from dsfforza.build import dsfcar
from dsfforza.convert import decal_shaders as ds
from dsfforza.convert import lamp_shaders as ls
from dsfforza.formats import chnk
from dsfforza.formats.vehicles import VSCT_RECORD
from dsfforza.game import car_render as cr


def _leaf(tag: str, data: bytes) -> chnk.Entry:
    return chnk.Entry(tag, 0, len(data), 1, 2, None, None, payload=data)


def _container(tag: str, children: list[chnk.Entry]) -> chnk.Entry:
    return chnk.Entry(tag, 0, 0, 1, 2, None, children)


def _parse_gppm_names(payload: bytes) -> dict[str, tuple[int, tuple[float, float, float, float]]]:
    _ver, stride, count, _pad = struct.unpack_from("<4I", payload, 0)
    out: dict[str, tuple[int, tuple[float, float, float, float]]] = {}
    for i in range(count):
        off = 16 + i * stride
        vals = struct.unpack_from("<4f", payload, off)
        ptype = struct.unpack_from("<I", payload, off + 16)[0]
        name = payload[off + 36 : off + 64].split(b"\0", 1)[0].decode("latin-1")
        out[name] = (ptype, vals)
    return out


def _pkg_car_sp_kind1(*gp_uids: bytes) -> bytes:
    """Build a valid car.sp whose kind-1 (interior) VEHC references `gp_uids`."""
    marcs = []
    for gp_uid in gp_uids:
        marh_data = bytearray(40)
        struct.pack_into("<I", marh_data, 0, next(iter(ls.COLOUR_PASSES)))
        marh_data[16:24] = gp_uid
        marcs.append(_container("MARC", [_leaf("MARH", bytes(marh_data))]))
    kind1 = make_vehc(None)
    kind1.children.append(_container("MDXN", [_container("DRSP", [_container("MACO", marcs)])]))
    records = b"".join(VSCT_RECORD.pack(266, 1, 2, 3, b"host", *range(6)) for _ in range(3))
    out = io.BytesIO()
    chnk.write_chunk(out, None, [make_vehc(1), kind1, make_vehc(None), _leaf("VSCT", records)])
    return out.getvalue()


def _manifest(reqs: list[str], car_sp: bytes) -> dict:
    return {
        "format": dsfcar.FORMAT,
        "format_version": dsfcar.FORMAT_VERSION,
        "key": "forza.fh4.FOR_MustangSVTCobraR_93",
        "version": 1,
        "requires": reqs,
        "car": {"file": dsfcar.CAR, "sha256": dsfcar.sha256(car_sp), "model_id": 1, "host": 266},
        "names": {
            "display": "Ford Mustang SVT Cobra R (1993)",
            "make": "Ford",
            "model": "Mustang",
            "maker_group": "FORD",
        },
        "garage": {"speed": 0.5, "strength": 0.5, "drift": 0.5},
        "images": {},
    }


def _dxt5_nm_tex(nx: float, ny: float, size: int = 4) -> np.ndarray:
    """Create a constant linear DXT5_NM texture (A = nx, G = ny, R = B = 0) in [0, 1]."""
    tex = np.zeros((size, size, 4), np.float32)
    tex[..., 3] = np.clip(0.5 * (nx + 1.0), 0.0, 1.0)
    tex[..., 1] = np.clip(0.5 * (ny + 1.0), 0.0, 1.0)
    return tex


def _flat_quad_scene(
    mat: cr.Material,
    *,
    normal: tuple[float, float, float] = (0.0, 0.0, -1.0),
    tangent: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 1.0),
    ao: float = 0.8,
) -> cr.Scene:
    """Two-triangle quad at z=0 in [-0.2, 0.2]^2 facing -Z (toward camera at z=-1)."""
    v0 = (-0.2, -0.2, 0.0)
    v1 = (0.2, -0.2, 0.0)
    v2 = (0.2, 0.2, 0.0)
    v3 = (-0.2, 0.2, 0.0)
    pos = np.array([[v0, v1, v2], [v0, v2, v3]], np.float32)
    nrm = np.broadcast_to(np.asarray(normal, np.float32), (2, 3, 3)).copy()
    uv = np.array([[[0.0, 1.0], [1.0, 1.0], [1.0, 0.0]], [[0.0, 1.0], [1.0, 0.0], [0.0, 0.0]]], np.float32)
    ao_arr = np.full((2, 3), ao, np.float32)
    mat_arr = np.zeros(2, np.int32)
    tan_arr = np.broadcast_to(np.asarray(tangent, np.float32), (2, 3, 4)).copy()
    return cr.Scene(pos, nrm, uv, ao_arr, mat_arr, [mat], tangent=tan_arr)


class TestCockpitEmbossGpchAndCapability(unittest.TestCase):
    def test_gpch_structure_gppm_and_asi_header_parity(self) -> None:
        self.assertEqual(ds.EMBOSS_CAPABILITY, "archive.cockpit_emboss_v1")
        uid = ds.EMBOSS_UIDS[ds.EMBOSS_LOD1]
        self.assertEqual(uid, struct.pack("<II", 0xF024A081, 100))
        self.assertIn(uid, ls.ALL_GPCH_UIDS)
        self.assertEqual(ls.verify_manifest(), [])

        entries = ls.build_gpch_entries()
        self.assertIn(ds.EMBOSS_LOD1, entries)
        got_uid, gpch = entries[ds.EMBOSS_LOD1]
        self.assertEqual(got_uid, uid)
        self.assertEqual([c.tag for c in gpch.children], ["GPCI", "GPVD", "GPPM", "GPTS", "GPUS"])
        self.assertEqual(gpch.children[1].payload, ls.GPVD_STANDARD)
        self.assertEqual(struct.unpack_from("<I", gpch.children[4].payload, 0)[0], 0xFEFF0901)

        params = _parse_gppm_names(gpch.children[2].payload)
        for required in (
            "g_PanelTransforms",
            "g_ObjectToWorld",
            "g_mtxWorldRotationToScreen",
            "g_WorldToCam",
            "g_fAlphaClip",
            "g_fNormalScale",
            "g_v4EmbossGloss",
            "g_v4EmbossTint",
            "g_texDiffuseMap",
            "g_samDiffuseMap",
            "g_texNormalMap",
            "g_samNormalMap",
            "g_texLightMap",
            "g_samLightMap",
            "g_texSphericalEnvMap",
            "g_samSphericalEnvMap",
            "g_texPSSM",
            "g_sPSSM",
        ):
            self.assertIn(required, params, f"missing GPPM parameter {required}")
        self.assertEqual(params["g_fNormalScale"][0], 1)
        self.assertAlmostEqual(params["g_fNormalScale"][1][0], 1.0)
        self.assertAlmostEqual(params["g_fAlphaClip"][1][0], -1.0)

        asi_hdr = (REPO / "tools/asi/src/lamp_shaders_data.h").read_text(encoding="utf-8")
        self.assertIn("kLampGpch_FORZA_CockpitEmboss_LOD1", asi_hdr)
        self.assertIn("0x00000064F024A081ULL", asi_hdr)
        self.assertEqual(asi_hdr, ls.format_asi_header())

    def test_dsfcar_capability_gating_and_requires_of(self) -> None:
        emboss_uid = ds.EMBOSS_UIDS[ds.EMBOSS_LOD1]
        car_sp = _pkg_car_sp_kind1(emboss_uid)

        self.assertIn(ds.EMBOSS_CAPABILITY, dsfcar.CAPABILITIES)
        reqs = dsfcar.shader_requirements(car_sp)
        self.assertEqual(reqs, [ds.EMBOSS_CAPABILITY])

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # Writing without archive.cockpit_emboss_v1 fails loudly so older plugins reject it.
            with self.assertRaises(ValueError) as ctx:
                dsfcar.write(
                    td_p / "missing_cap.dsfcar",
                    _manifest(["archive.packages", "archive.ids"], car_sp),
                    car_sp,
                    {},
                )
            self.assertIn("archive.cockpit_emboss_v1", str(ctx.exception))

            # Writing with archive.cockpit_emboss_v1 succeeds, passes validate(), and surfaces in requires_of().
            ok_path = dsfcar.write(
                td_p / "ok_emboss.dsfcar",
                _manifest(["archive.packages", "archive.ids", ds.EMBOSS_CAPABILITY], car_sp),
                car_sp,
                {},
            )
            self.assertEqual(dsfcar.validate(ok_path), [])
            self.assertIn(ds.EMBOSS_CAPABILITY, dsfcar.requires_of(ok_path))

        # A vanilla car.sp does NOT require archive.cockpit_emboss_v1.
        vanilla_sp = _pkg_car_sp_kind1(bytes.fromhex("4433221164000000"))
        self.assertEqual(dsfcar.shader_requirements(vanilla_sp), [])

    def test_make_emboss_marps_roundtrip_into_car_render_material(self) -> None:
        spec = ds.EmbossSpec(clip=0.5, normal_scale=-2.5, gloss=(0.05, 32.0, 0.04, 0.35), tint=(0.8, 0.7, 0.6, 0.0))
        diff_uid = bytes.fromhex("1122334455667788")
        nrm_uid = bytes.fromhex("8877665544332211")
        marps = ds.make_emboss_marps(spec, diff_uid, nrm_uid)
        marc = _container("MARC", [_leaf("MARP", payload) for payload in marps])
        maco = _container("MACO", [marc])
        floats, vec4s, tex_uids = cr._marp_params(io.BytesIO(), maco)
        self.assertAlmostEqual(floats["g_fAlphaClip"], 0.5)
        self.assertAlmostEqual(floats["g_fNormalScale"], -2.5)
        self.assertEqual(tex_uids["g_texDiffuseMap"], diff_uid)
        self.assertEqual(tex_uids["g_texNormalMap"], nrm_uid)

        mat = cr.Material("interior", None, np.ones(3, np.float32))
        info = {"path": "FORZA_CockpitEmboss_test", "floats": floats, "vec4s": vec4s, "tex_uids": tex_uids}
        cr._configure_vehicle_material(
            mat,
            b"\x01" * 8,
            info,
            "forza_cockpitemboss_test",
            lambda _u: (None, False),
            cr.DEFAULT_PAINT,
            physical=True,
        )
        self.assertEqual(mat.program, "emboss")
        self.assertTrue(mat.alpha_test)
        assert mat.emboss is not None
        self.assertAlmostEqual(mat.emboss.normal_scale, -2.5)
        self.assertAlmostEqual(mat.emboss.gloss[0], 0.05)
        self.assertAlmostEqual(mat.emboss.gloss[3], 0.35)
        self.assertAlmostEqual(mat.emboss.tint[0], 0.8)


class TestHandednessAndCarRenderEmboss(unittest.TestCase):
    def test_fh4_to_dsf_improper_transform_flips_handedness_exactly(self) -> None:
        """M = Placement @ M_mesh = diag(-1, +1, +1) has det(M) = -1; packing h_dsf = -h_fh4
        reproduces M @ N_bump_fh4 identically for arbitrary normals, tangents, handedness, and scale."""
        rng = np.random.default_rng(1313)
        m_mat = np.diag([-1.0, 1.0, 1.0])
        for _ in range(32):
            n_f = rng.normal(size=3)
            n_f /= np.linalg.norm(n_f)
            t_raw = rng.normal(size=3)
            t_f = t_raw - np.dot(t_raw, n_f) * n_f
            t_f /= np.linalg.norm(t_f)
            h_f = float(rng.choice([-1.0, 1.0]))
            nx, ny = rng.uniform(-0.6, 0.6, size=2)
            nz = float(np.sqrt(max(0.0, 1.0 - nx * nx - ny * ny)))
            scale = float(rng.uniform(-4.0, 4.0))

            b_f = np.cross(n_f, t_f) * h_f
            b_f /= np.linalg.norm(b_f)
            nb_f = nz * n_f + (scale * nx) * t_f + (scale * -ny) * b_f
            nb_f /= np.linalg.norm(nb_f)
            want_dsf = m_mat @ nb_f

            n_d = m_mat @ n_f
            t_d = m_mat @ t_f
            h_d = -h_f  # det(M) * h_f
            b_d = np.cross(n_d, t_d) * h_d
            b_d /= np.linalg.norm(b_d)
            got_dsf = nz * n_d + (scale * nx) * t_d + (scale * -ny) * b_d
            got_dsf /= np.linalg.norm(got_dsf)
            np.testing.assert_allclose(got_dsf, want_dsf, atol=1e-6)

    def test_hemisphere_ambient_responds_to_nbump_with_directional_light_off(self) -> None:
        """In PSSM cabin shadow (lighting.key == 0), hemisphere ambient must vary with N_bump.y
        and flip sign cleanly between +normal_scale and -normal_scale."""
        # N = (0, 0, -1), T = (1, 0, 0), h = +1 -> B = cross(N, T) * (+1) = (0, -1, 0).
        # With ny = +0.5 -> -ny * B = (0, +0.5, 0) (tilts N_bump upward when scale > 0, downward when scale < 0).
        diff_tex = np.full((4, 4, 4), 0.7, np.float32)
        diff_tex[..., 3] = 1.0
        nrm_tex = _dxt5_nm_tex(nx=0.0, ny=0.5)
        shadow_only = cr.Lighting("cabin_shadow", env=0.0, ambient=1.0, key=0.0)
        cam = cr.Camera(0.0, 0.0, 1.0, eye=(0.0, 0.0, -1.0), look=(0.0, 0.0, 1.0), fov=45.0)

        def _center_luma(scale: float, *, handedness: float = 1.0) -> float:
            mat = cr.Material(
                "textured",
                diff_tex,
                np.ones(3, np.float32),
                program="emboss",
                emboss=cr.Emboss(clip=-1.0, normal_scale=scale, gloss=(0.0, 24.0, 0.0, 0.0)),
                normal_map=nrm_tex,
            )
            scene = _flat_quad_scene(mat, normal=(0.0, 0.0, -1.0), tangent=(1.0, 0.0, 0.0, handedness))
            view = cr._View(scene, cam, 32, 32)
            frame = cr.rasterize(scene, view)
            col, _ = cr.shade(scene, frame, shadow_only, shadow=False)
            return float(col.reshape(32, 32, 3)[16, 16].mean())

        up_pos = _center_luma(+2.0)
        flat = _center_luma(0.0)
        down_neg = _center_luma(-2.0)
        self.assertGreater(up_pos, flat + 0.05)
        self.assertLess(down_neg, flat - 0.05)
        # Flipping handedness (+1 -> -1) flips B and matches negating normal_scale.
        flipped_h = _center_luma(+2.0, handedness=-1.0)
        self.assertAlmostEqual(flipped_h, down_neg, places=5)

    def test_directional_specular_and_env_terms_respond_to_nbump_and_flip_with_scale(self) -> None:
        diff_tex = np.full((4, 4, 4), 0.6, np.float32)
        diff_tex[..., 3] = 1.0
        nrm_tex = _dxt5_nm_tex(nx=0.45, ny=0.45)
        cam = cr.Camera(0.0, 0.0, 1.0, eye=(0.0, 0.0, -1.0), look=(0.0, 0.0, 1.0), fov=45.0)

        def _eval(
            scale: float, lighting: cr.Lighting, gloss: tuple[float, float, float, float], tint=(1.0, 1.0, 1.0, 0.0)
        ) -> float:
            mat = cr.Material(
                "textured",
                diff_tex,
                np.ones(3, np.float32),
                program="emboss",
                emboss=cr.Emboss(clip=-1.0, normal_scale=scale, gloss=gloss, tint=tint),
                normal_map=nrm_tex,
            )
            scene = _flat_quad_scene(mat, normal=(0.0, 0.0, -1.0), tangent=(1.0, 0.0, 0.0, 1.0))
            view = cr._View(scene, cam, 32, 32)
            frame = cr.rasterize(scene, view)
            col, _ = cr.shade(scene, frame, lighting, shadow=False)
            return float(col.reshape(32, 32, 3)[16, 16].mean())

        # Directional diffuse only
        dir_only = cr.Lighting("dir_only", env=0.0, ambient=0.0, key=1.0)
        self.assertNotAlmostEqual(
            _eval(+2.0, dir_only, (0.0, 24.0, 0.0, 0.0)), _eval(-2.0, dir_only, (0.0, 24.0, 0.0, 0.0)), places=3
        )

        # Specular only (black diffuse tint)
        spec_pos = _eval(+2.0, dir_only, (1.0, 16.0, 0.0, 0.0), tint=(0.0, 0.0, 0.0, 0.0))
        spec_neg = _eval(-2.0, dir_only, (1.0, 16.0, 0.0, 0.0), tint=(0.0, 0.0, 0.0, 0.0))
        self.assertGreater(abs(spec_pos - spec_neg), 1e-3)

        # Environment reflection only
        env_only = cr.Lighting("env_only", env=1.0, ambient=0.0, key=0.0)
        env_pos = _eval(+2.0, env_only, (0.0, 24.0, 1.0, 1.0))
        env_neg = _eval(-2.0, env_only, (0.0, 24.0, 1.0, 1.0))
        self.assertGreater(env_pos, env_neg + 1e-3)

    def test_alpha_cutout_and_degenerate_tangent_guard(self) -> None:
        # Left half opaque (alpha=1), right half transparent (alpha=0).
        diff_tex = np.zeros((4, 4, 4), np.float32)
        diff_tex[:, :2, :3] = 0.8
        diff_tex[:, :2, 3] = 1.0
        nrm_tex = _dxt5_nm_tex(nx=0.4, ny=-0.3)
        mat = cr.Material(
            "textured",
            diff_tex,
            np.ones(3, np.float32),
            program="emboss",
            alpha_test=True,
            emboss=cr.Emboss(clip=0.5, normal_scale=2.0),
            normal_map=nrm_tex,
        )
        # Degenerate zero tangent must not produce NaN.
        scene = _flat_quad_scene(mat, normal=(0.0, 0.0, -1.0), tangent=(0.0, 0.0, 0.0, 1.0))
        cam = cr.Camera(0.0, 0.0, 1.0, eye=(0.0, 0.0, -1.0), look=(0.0, 0.0, 1.0), fov=45.0)
        view = cr._View(scene, cam, 32, 32)
        frame = cr.rasterize(scene, view)
        col, alpha = cr.shade(scene, frame, cr.DAY, shadow=False)
        self.assertTrue(np.isfinite(col).all())
        a2d = alpha.reshape(32, 32)
        # Camera fwd=(0,0,+1) has right=(-1,0,0), so u<0.5 (x<0) lands on screen right (col 20)
        # and u>=0.5 (x>0, clipped) lands on screen left (col 12).
        self.assertGreater(float(a2d[16, 20]), 0.5)
        self.assertEqual(float(a2d[16, 12]), 0.0)

    def test_non_orthogonal_interpolated_tangent_matches_fh4_pso_direct_normalize(self) -> None:
        """FH4 PSO L132-134 normalizes interpolated T directly (no Gram-Schmidt).
        Verify dot(N, T) = 0.5 matches direct normalization rather than Gram-Schmidt."""
        # N = (0, 0, -1), T = (sqrt(3)/2, 0, -0.5) => unit T with dot(N, T) = +0.5.
        # With nx = 0.6, ny = 0, nz = 0.8, scale = 1.0:
        #   Direct T:      N_bump = normalize(0.8*(0,0,-1) + 0.6*(sqrt(3)/2, 0, -0.5))
        #                         = normalize((0.519615, 0, -1.1)) -> N_bump.z = -0.904194
        #   Gram-Schmidt:  T_gs = (1, 0, 0) -> N_bump = (0.6, 0, -0.8) -> N_bump.z = -0.8
        # Under light = (0, 0, -1) (camera direction), directional diffuse is proportional to -N_bump.z.
        diff_tex = np.full((4, 4, 4), 1.0, np.float32)
        nrm_tex = _dxt5_nm_tex(nx=0.6, ny=0.0)
        mat = cr.Material(
            "textured",
            diff_tex,
            np.ones(3, np.float32),
            program="emboss",
            emboss=cr.Emboss(clip=-1.0, normal_scale=1.0, gloss=(0.0, 24.0, 0.0, 0.0)),
            normal_map=nrm_tex,
        )
        n_vec = np.array([[0.0, 0.0, -1.0]], np.float32)
        t_nonortho = np.array([[np.sqrt(3.0) / 2.0, 0.0, -0.5, 1.0]], np.float32)
        t_ortho = np.array([[1.0, 0.0, 0.0, 1.0]], np.float32)
        uv = np.array([[0.5, 0.5]], np.float32)
        ao = np.array([1.0], np.float32)
        ray = np.array([[0.0, 0.0, 1.0]], np.float32)
        light = np.array([0.0, 0.0, -1.0], np.float32)
        dir_only = cr.Lighting("dir_only", env=0.0, ambient=0.0, key=1.0)
        cam = cr.Camera(0.0, 0.0, 1.0, eye=(0.0, 0.0, -1.0), look=(0.0, 0.0, 1.0), fov=45.0)
        view = cr._View(_flat_quad_scene(mat), cam, 16, 16)

        rgb_direct, _ = cr._shade_emboss(mat, view, light, n_vec, uv, ao, ray, dir_only, t_nonortho)
        rgb_gs, _ = cr._shade_emboss(mat, view, light, n_vec, uv, ao, ray, dir_only, t_ortho)
        want_direct = (1.1 / np.hypot(0.6 * np.sqrt(3.0) / 2.0, 1.1)) * cr.KEY_POWER
        want_gs = 0.8 * cr.KEY_POWER
        self.assertAlmostEqual(float(rgb_direct[0, 0]), float(want_direct), places=4)
        self.assertAlmostEqual(float(rgb_gs[0, 0]), float(want_gs), places=4)
        self.assertGreater(float(rgb_direct[0, 0]) - float(rgb_gs[0, 0]), 0.08)

    def test_interior_direct_ao_scales_ambient_and_directional_identically(self) -> None:
        """Match vanilla GPCH 169 (_Interior, PS 92496A8B L346): both ambient and directional/specular
        scale directly by vertex ao (no 1 + 0.66 * (ao - 1) directional seam at ao = 0.5)."""
        diff_tex = np.full((4, 4, 4), 0.8, np.float32)
        diff_tex[..., 3] = 1.0
        nrm_tex = _dxt5_nm_tex(nx=0.0, ny=0.0)
        cam = cr.Camera(0.0, 0.0, 1.0, eye=(0.0, 0.0, -1.0), look=(0.0, 0.0, 1.0), fov=45.0)
        mat = cr.Material(
            "textured",
            diff_tex,
            np.ones(3, np.float32),
            program="emboss",
            emboss=cr.Emboss(clip=-1.0, normal_scale=1.0, gloss=(0.03, 24.0, 0.04, 0.25)),
            normal_map=nrm_tex,
        )

        def _render_at(ao_val: float, lighting: cr.Lighting) -> float:
            scene = _flat_quad_scene(mat, normal=(0.0, 0.0, -1.0), tangent=(1.0, 0.0, 0.0, 1.0), ao=ao_val)
            view = cr._View(scene, cam, 32, 32)
            frame = cr.rasterize(scene, view)
            col, _ = cr.shade(scene, frame, lighting, shadow=False)
            return float(col.reshape(32, 32, 3)[16, 16].mean())

        for lighting in (
            cr.Lighting("amb_only", env=0.0, ambient=1.0, key=0.0),
            cr.Lighting("dir_only", env=0.0, ambient=0.0, key=1.0),
            cr.DAY,
        ):
            full = _render_at(1.0, lighting)
            half = _render_at(0.5, lighting)
            self.assertGreater(full, 0.0)
            self.assertAlmostEqual(half / full, 0.5, places=5, msg=lighting.name)

    def test_opposite_source_normal_reverses_ny_ambient_relief_like_hlsl(self) -> None:
        """car_render must pass unflipped geometric N to _shade_emboss so opposite source normals
        (dot(N, ray) > 0 vs < 0) reverse cross(N, T) * h and ny ambient relief identically to HLSL."""
        diff_tex = np.full((4, 4, 4), 0.7, np.float32)
        diff_tex[..., 3] = 1.0
        nrm_tex = _dxt5_nm_tex(nx=0.0, ny=0.5)
        shadow_only = cr.Lighting("cabin_shadow", env=0.0, ambient=1.0, key=0.0)
        cam = cr.Camera(0.0, 0.0, 1.0, eye=(0.0, 0.0, -1.0), look=(0.0, 0.0, 1.0), fov=45.0)

        def _center_luma(normal: tuple[float, float, float], scale: float) -> float:
            mat = cr.Material(
                "textured",
                diff_tex,
                np.ones(3, np.float32),
                program="emboss",
                emboss=cr.Emboss(clip=-1.0, normal_scale=scale, gloss=(0.0, 24.0, 0.0, 0.0)),
                normal_map=nrm_tex,
            )
            scene = _flat_quad_scene(mat, normal=normal, tangent=(1.0, 0.0, 0.0, 1.0))
            view = cr._View(scene, cam, 32, 32)
            frame = cr.rasterize(scene, view)
            col, _ = cr.shade(scene, frame, shadow_only, shadow=False)
            return float(col.reshape(32, 32, 3)[16, 16].mean())

        # N = (0, 0, -1) (facing camera): B = cross(N, T) = (0, -1, 0), -ny * B = (0, +0.5, 0) -> brighter.
        # N = (0, 0, +1) (opposite):      B = cross(N, T) = (0, +1, 0), -ny * B = (0, -0.5, 0) -> darker.
        flat_front = _center_luma((0.0, 0.0, -1.0), 0.0)
        pos_front = _center_luma((0.0, 0.0, -1.0), +2.0)
        pos_back = _center_luma((0.0, 0.0, +1.0), +2.0)
        neg_front = _center_luma((0.0, 0.0, -1.0), -2.0)
        self.assertGreater(pos_front, flat_front + 0.05)
        self.assertLess(pos_back, flat_front - 0.05)
        self.assertAlmostEqual(pos_back, neg_front, places=5)


if __name__ == "__main__":
    unittest.main()
