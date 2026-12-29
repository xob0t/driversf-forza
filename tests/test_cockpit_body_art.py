"""Tests for kind-1 (DriverEye) painted body artwork over live vehicle paint (#1356)."""

from __future__ import annotations

import copy
import io
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from tests.test_cockpit import _minimal_kind1_interior_with_stride32
from tests.test_decals import _template as decal_maco_template

from dsfforza import _accel
from dsfforza.convert import cockpit, decals, forza2dsf, glass
from dsfforza.convert import forza_materials as fm
from dsfforza.convert.cockpit import body_art, chase
from dsfforza.convert.cockpit import interior as ci
from dsfforza.convert.cockpit.visibility import cull_sections
from dsfforza.formats import carbin
from dsfforza.formats.vehicle_mesh import child, payload


class _MemAtlasCache:
    """In-memory `_CockpitAtlasCache` substitute returning fixed RGBA arrays per family."""

    def __init__(self, images: dict[str, np.ndarray]):
        self._images = {k: (v.shape[1], v.shape[0], v.tobytes()) for k, v in images.items()}
        self._main = self

    def get(self, family: str):
        if family not in self._images:
            raise FileNotFoundError(family)
        return self._images[family]


def _two_tri_verts(uv_a, uv_b, uv1=(0.75, 0.25)):
    """6 vertices forming 2 disjoint triangles with distinct UV0 footprints and fixed UV1."""
    verts = []
    for k, uvs in enumerate((uv_a, uv_b)):
        x0 = float(k)
        for j, uv in enumerate(uvs):
            verts.append(carbin.Vertex((x0 + 0.1 * j, 0.5, -1.0 - 0.1 * j), uv, uv1, (0.0, 1.0, 0.0)))
    return verts


class CockpitBodyArtTests(unittest.TestCase):
    def test_non_livery_hood_body_splits_alpha_art_from_plain_paint(self):
        # 64x64 nodamage_LOD0: left quadrant [0..16, 0..16] has red bird artwork (alpha 200);
        # right half [32..64] is alpha 0 plain live paint.
        img = np.zeros((64, 64, 4), np.uint8)
        img[2:14, 2:14] = (210, 40, 30, 200)
        verts = _two_tri_verts(
            ((0.05, 0.05), (0.18, 0.05), (0.05, 0.18)),  # tri 0: inside bird (alpha 200)
            ((0.60, 0.60), (0.80, 0.60), (0.60, 0.80)),  # tri 1: plain paint (alpha 0)
            uv1=(0.8, 0.4),
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        sub = carbin.SubSection("body", 0, 4, xf, [0, 1, 2, 3, 4, 5])
        hood = carbin.Section("hooda", (0, 0, 0), (0, 0, 0), (1, 1, 1), [], verts, [sub])
        atlases = _MemAtlasCache({fm.NODAMAGE: img})

        with tempfile.TemporaryDirectory() as td:
            plan = body_art.plan_cockpit_decals(
                Path(td),
                [hood],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda s: fm.is_cockpit_exterior(s.name),
                settings={},
                factory_livery=False,
            )

        self.assertEqual(set(plan.routes), {id(sub)})
        np.testing.assert_array_equal(plan.routes[id(sub)].selected, [True, False])
        self.assertEqual(plan.triangles, {"ext_body": 1})
        fam, spec = plan.materials["ext_body"]
        self.assertEqual(fam, fm.NODAMAGE)
        self.assertEqual(spec.clip, -1.0)
        self.assertEqual(spec.mode, (1.0, 1.0, 1.0, 1.0))  # live paint blend + live clearcoat
        # Packed sheet crops down from 64x64 to only the bird rect.
        self.assertLess(
            plan.layouts[fm.NODAMAGE].dst_size[0] * plan.layouts[fm.NODAMAGE].dst_size[1],
            64 * 64,
        )

        paint_uid = ci.INTERIOR_PAINT
        decal_uid = b"\xde\xca\x10\x00\x00\x00\x00\x01"
        mats = ci.InteriorMaterials(
            textured=b"\x01" * 8,
            needles=None,
            texture=b"\x02" * 8,
            shared={"paint": paint_uid, "glass": None, "trim": None, "chrome": None, "tyre": None, "skip": None},
            layout={paint_uid: (32, 5), decal_uid: (32, 5)},
            needle_part=None,
            cabin_part=0,
        )
        paint_uv = (0.835, 0.703)
        binding = ci.CockpitBinding(
            None,
            mats,
            paint_uv,
            outside=lambda s: fm.is_cockpit_exterior(s.name),
            decal_plan=plan,
            decal_materials={"ext_body": decal_uid},
        )
        place = forza2dsf.Placement(0.0, 0.0)
        bonnet_s9 = bytes((4, 4, 0, 1))

        def _build(*, use_accel: bool, keep=None):
            b = forza2dsf.Builder(b"test", layout={paint_uid: (32, 5), decal_uid: (32, 5)})
            ctx = (
                mock.patch.object(_accel, "load", return_value=None)
                if not use_accel
                else mock.patch.object(_accel, "load", wraps=_accel.load)
            )
            with ctx:
                subs = forza2dsf.add_geometry(
                    b,
                    [hood],
                    0,
                    place,
                    wheel=False,
                    textures=binding,
                    merge=True,
                    shared=mats.shared,
                    skin={"hooda": bonnet_s9},
                    keep=keep,
                )
            return bytes(b.buffers[32]), list(b.indices), subs

        raw_slow, idx_slow, subs_slow = _build(use_accel=False, keep=lambda *_: True)
        raw_py, idx_py, _ = _build(use_accel=False, keep=None)
        self.assertEqual(raw_slow, raw_py)
        self.assertEqual(idx_slow, idx_py)
        if _accel.load() is not None:
            raw_c, idx_c, _ = _build(use_accel=True, keep=None)
            self.assertEqual(raw_slow, raw_c)
            self.assertEqual(idx_slow, idx_c)

        # Two submodels: tri 0 on FORZA_Decal_ext_body, tri 1 on INTERIOR_PAINT; both carry bonnet_s9 & uv1.
        self.assertEqual([s.material for s in subs_slow], [decal_uid, paint_uid])
        self.assertEqual([s.index_count for s in subs_slow], [3, 3])
        for s in subs_slow:
            for vi in range(s.base_vertex, s.base_vertex + 3):
                off = vi * 32
                got_uv1 = np.frombuffer(raw_slow, "<f2", count=2, offset=off + 12)
                np.testing.assert_allclose(got_uv1, [0.8, 0.4], atol=1e-3)
                self.assertEqual(raw_slow[off + 16 : off + 20], bonnet_s9)
        # Plain-paint submodel writes paint_uv at UV0.
        paint_uv0 = np.frombuffer(raw_slow, "<f2", count=2, offset=subs_slow[1].base_vertex * 32 + 8)
        np.testing.assert_allclose(paint_uv0, paint_uv, atol=1e-3)

    def test_plain_paint_body_only_adds_no_decal_route(self):
        img = np.zeros((32, 32, 4), np.uint8)
        verts = _two_tri_verts(
            ((0.1, 0.1), (0.3, 0.1), (0.1, 0.3)),
            ((0.5, 0.5), (0.7, 0.5), (0.5, 0.7)),
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        hood = carbin.Section(
            "hooda",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            [],
            verts,
            [carbin.SubSection("body", 0, 4, xf, [0, 1, 2, 3, 4, 5])],
        )
        shell = carbin.Section(
            "body",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            verts,
            [],
            [carbin.SubSection("body", 1, 4, xf, [0, 1, 2, 3, 4, 5])],
        )
        atlases = _MemAtlasCache({fm.NODAMAGE: img, ci.MAIN_NODAMAGE: img})
        with tempfile.TemporaryDirectory() as td:
            plan = body_art.plan_cockpit_decals(
                Path(td),
                [hood],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda _: True,
                settings={},
                factory_livery=False,
                shell=[shell],
                shell_lod=1,
            )
        self.assertFalse(plan.routes)
        self.assertFalse(plan.materials)
        self.assertFalse(plan.textures)

    def test_non_unit_paint_scale_routes_all_triangles_even_at_alpha_zero(self):
        img = np.zeros((16, 16, 4), np.uint8)
        verts = _two_tri_verts(
            ((0.1, 0.1), (0.3, 0.1), (0.1, 0.3)),
            ((0.5, 0.5), (0.7, 0.5), (0.5, 0.7)),
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        sub = carbin.SubSection("body_3", 0, 4, xf, [0, 1, 2, 3, 4, 5])
        hood = carbin.Section("hooda", (0, 0, 0), (0, 0, 0), (1, 1, 1), [], verts, [sub])
        atlases = _MemAtlasCache({fm.NODAMAGE: img})
        with tempfile.TemporaryDirectory() as td:
            plan = body_art.plan_cockpit_decals(
                Path(td),
                [hood],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda _: True,
                settings={"body_3": {"PaintScale": 0.27}},
                factory_livery=False,
            )
        self.assertEqual(set(plan.routes), {id(sub)})
        self.assertTrue(plan.routes[id(sub)].selected.all())
        self.assertEqual(plan.materials["ext_body_3"][1].mode, (1.0, 0.27, 1.0, 1.0))

    def test_body_art_coexists_with_clipped_badge_on_same_sheet(self):
        # Semi-transparent anti-aliased body edge (alpha=40) + opaque badge (alpha=255) on same sheet.
        img = np.zeros((64, 64, 4), np.uint8)
        img[4:12, 4:12] = (180, 150, 40, 40)  # body soft edge: alpha > 0, alpha < 128
        img[40:52, 40:52] = (255, 255, 255, 255)  # badge ink: alpha >= 128
        verts = _two_tri_verts(
            ((0.08, 0.08), (0.16, 0.08), (0.08, 0.16)),  # over soft alpha=40
            ((0.65, 0.65), (0.78, 0.65), (0.65, 0.78)),  # over opaque alpha=255
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        body_sub = carbin.SubSection("body", 0, 4, xf, [0, 1, 2])
        badge_sub = carbin.SubSection("badge", 0, 4, xf, [0, 1, 2, 3, 4, 5])
        hood = carbin.Section("hooda", (0, 0, 0), (0, 0, 0), (1, 1, 1), [], verts, [body_sub, badge_sub])
        atlases = _MemAtlasCache({fm.NODAMAGE: img})

        with tempfile.TemporaryDirectory() as td:
            plan = body_art.plan_cockpit_decals(
                Path(td),
                [hood],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda _: True,
                settings={},
                factory_livery=False,
            )

        self.assertEqual(set(plan.textures), {fm.NODAMAGE})
        self.assertEqual(set(plan.materials), {"badge", "ext_body"})
        # Badge culls tri 0 (alpha 40 < 128) and keeps tri 1; body keeps tri 0 via opaque layout.
        np.testing.assert_array_equal(plan.routes[id(badge_sub)].selected, [False, True])
        np.testing.assert_array_equal(plan.routes[id(body_sub)].selected, [True])
        raw_uv0 = np.array([[[0.08, 0.08], [0.16, 0.08], [0.08, 0.16]]])
        keep_badge, _, _, _ = plan.layout_for(plan.sub_info[id(badge_sub)]).map_batch(raw_uv0, xf)
        keep_body, mapped_body, _, _ = plan.layout_for(plan.sub_info[id(body_sub)]).map_batch(raw_uv0, xf)
        self.assertFalse(keep_badge.any())
        self.assertIsNone(keep_body)
        self.assertEqual(mapped_body.shape, (1, 3, 2))

    def test_shell_body_art_uses_main_nodamage_sheet_separately_from_lod0(self):
        # Opposite alpha halves on nodamage_LOD0 vs main nodamage.
        lod0_img = np.zeros((32, 32, 4), np.uint8)
        lod0_img[:, :16] = (200, 30, 20, 255)
        main_img = np.zeros((32, 32, 4), np.uint8)
        main_img[:, 16:] = (20, 30, 200, 255)
        verts = _two_tri_verts(
            ((0.10, 0.10), (0.30, 0.10), (0.10, 0.30)),  # left half: alpha>0 on lod0, alpha=0 on main
            ((0.60, 0.10), (0.80, 0.10), (0.60, 0.30)),  # right half: alpha=0 on lod0, alpha>0 on main
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        hood_sub = carbin.SubSection("body", 0, 4, xf, [0, 1, 2, 3, 4, 5])
        shell_sub = carbin.SubSection("body_2", 1, 4, xf, [0, 1, 2, 3, 4, 5])
        hood = carbin.Section("hooda", (0, 0, 0), (0, 0, 0), (1, 1, 1), [], verts, [hood_sub])
        shell = carbin.Section("body", (0, 0, 0), (0, 0, 0), (1, 1, 1), verts, [], [shell_sub])
        atlases = _MemAtlasCache({fm.NODAMAGE: lod0_img, ci.MAIN_NODAMAGE: main_img})

        with tempfile.TemporaryDirectory() as td:
            plan = body_art.plan_cockpit_decals(
                Path(td),
                [hood],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda _: True,
                settings={},
                factory_livery=False,
                lod0=True,
                shell=[shell],
                shell_lod=1,
            )

        self.assertEqual(set(plan.textures), {fm.NODAMAGE, ci.MAIN_NODAMAGE})
        self.assertEqual(plan.sub_info[id(hood_sub)], ("ext_body", fm.NODAMAGE))
        self.assertEqual(plan.sub_info[id(shell_sub)], ("main_ext_body_2", ci.MAIN_NODAMAGE))
        np.testing.assert_array_equal(plan.routes[id(hood_sub)].selected, [True, False])
        np.testing.assert_array_equal(plan.routes[id(shell_sub)].selected, [False, True])

    def test_cabin_body_respects_remap_and_chase_binding_lazy_cull(self):
        img = np.zeros((32, 32, 4), np.uint8)
        img[:, :16] = (220, 220, 220, 255)
        verts = _two_tri_verts(
            ((0.10, 0.10), (0.30, 0.10), (0.10, 0.30)),  # alpha 255
            ((0.60, 0.10), (0.80, 0.10), (0.60, 0.30)),  # alpha 0
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        body_sub = carbin.SubSection("body", 0, 4, xf, [0, 1, 2, 3, 4, 5])
        body2_sub = carbin.SubSection("body_2", 0, 4, xf, [0, 1, 2, 3, 4, 5])
        cabin = carbin.Section("interior", (0, 0, 0), (0, 0, 0), (1, 1, 1), [], verts, [body_sub, body2_sub])
        atlases = _MemAtlasCache({fm.NODAMAGE: img})

        with tempfile.TemporaryDirectory() as td:
            plan = body_art.plan_cockpit_decals(
                Path(td),
                [cabin],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda s: fm.is_cockpit_exterior(s.name),
                settings={},
                factory_livery=False,
            )

        # Cabin `body` remaps to `cockpit_body` (reads nodamage_LOD0); cabin `body_2` does not exist in Forza.
        self.assertEqual(set(plan.routes), {id(body_sub)})
        np.testing.assert_array_equal(plan.routes[id(body_sub)].selected, [True, False])

        # Verify ChaseBinding splits lazily-culled copies accurately in both fast and slow paths.
        paint_uid = ci.INTERIOR_PAINT
        decal_uid = b"\xde\xca\x10\x00\x00\x00\x00\x02"
        mats = ci.InteriorMaterials(
            textured=b"\x01" * 8,
            needles=None,
            texture=b"\x02" * 8,
            shared={"paint": paint_uid, "glass": None, "trim": None, "chrome": None, "tyre": None, "skip": None},
            layout={paint_uid: (32, 5), decal_uid: (32, 5)},
            needle_part=None,
            cabin_part=0,
        )
        fake_texturing = SimpleNamespace(
            submaterial=lambda _s, _u: SimpleNamespace(role=fm.PAINT, kind="none", family=None),
            _uses_atlas=lambda _m: False,
            material=lambda _s, _u: fm.PAINT,
        )
        inner = ci.CockpitBinding(
            fake_texturing,
            mats,
            (0.835, 0.703),
            outside=lambda s: fm.is_cockpit_exterior(s.name),
            decal_plan=plan,
            decal_materials={"ext_body": decal_uid},
        )
        cb = chase.ChaseBinding(inner, {})
        # Keep only triangle 1 (alpha 0) -> lazily-culled copy re-indexes it to index 0!
        culled_plain = cull_sections([cabin], {(0, 0): [1]})
        b1 = forza2dsf.Builder(b"ch01", layout={paint_uid: (32, 5), decal_uid: (32, 5)})
        subs_plain = forza2dsf.add_geometry(
            b1, culled_plain, 0, forza2dsf.Placement(0.0, 0.0), wheel=False, textures=cb, merge=True, shared=mats.shared
        )
        self.assertEqual([s.material for s in subs_plain], [paint_uid])

        # Keep both triangles -> lazily-culled copy splits tri 0 (decal) and tri 1 (paint) identically in fast & slow.
        culled_both = cull_sections([cabin], {(0, 0): [0, 1]})
        b_fast = forza2dsf.Builder(b"ch02", layout={paint_uid: (32, 5), decal_uid: (32, 5)})
        b_slow = forza2dsf.Builder(b"ch02", layout={paint_uid: (32, 5), decal_uid: (32, 5)})
        subs_fast = forza2dsf.add_geometry(
            b_fast,
            culled_both,
            0,
            forza2dsf.Placement(0.0, 0.0),
            wheel=False,
            textures=cb,
            merge=True,
            shared=mats.shared,
        )
        forza2dsf.add_geometry(
            b_slow,
            culled_both,
            0,
            forza2dsf.Placement(0.0, 0.0),
            wheel=False,
            textures=cb,
            merge=True,
            shared=mats.shared,
            keep=lambda *_: True,
        )
        self.assertEqual([s.material for s in subs_fast], [decal_uid, paint_uid])
        self.assertEqual(bytes(b_fast.buffers[32]), bytes(b_slow.buffers[32]))
        self.assertEqual(b_fast.indices, b_slow.indices)

    def test_factory_livery_and_fh4_scenes_unchanged(self):
        img = np.full((16, 16, 4), (200, 50, 40, 255), np.uint8)
        verts = _two_tri_verts(
            ((0.1, 0.1), (0.3, 0.1), (0.1, 0.3)),
            ((0.5, 0.5), (0.7, 0.5), (0.5, 0.7)),
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        hood = carbin.Section(
            "hooda",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            [],
            verts,
            [carbin.SubSection("body", 0, 4, xf, [0, 1, 2, 3, 4, 5])],
        )
        atlases = _MemAtlasCache({fm.NODAMAGE: img})
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            # 1. factory_livery=True matches decals.plan_cockpit exactly.
            p_base = decals.plan_cockpit(
                folder,
                [hood],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda _: True,
                settings={},
                factory_livery=True,
            )
            p_new = body_art.plan_cockpit_decals(
                folder,
                [hood],
                atlases=atlases,
                classifier=fm.classify_cockpit,
                outside=lambda _: True,
                settings={},
                factory_livery=True,
            )
            self.assertEqual(p_base.materials, p_new.materials)
            self.assertEqual(p_base.textures, p_new.textures)
            # 2. FH4 scene_atlas (decoded_atlas is not None) adds zero Xbox body routes.
            with fm.scene_atlas(folder, 16, 16, img.tobytes()):
                p_fh4 = body_art.plan_cockpit_decals(
                    folder,
                    [hood],
                    atlases=atlases,
                    classifier=fm.classify_cockpit,
                    outside=lambda _: True,
                    settings={},
                    factory_livery=False,
                )
            self.assertFalse(p_fh4.routes)

    def test_convert_interior_installs_body_art_maco_and_preserves_bonnet_skin(self):
        interior, _drsp = _minimal_kind1_interior_with_stride32()
        img_nd = np.zeros((64, 64, 4), np.uint8)
        img_nd[4:20, 4:20] = (200, 30, 20, 255)
        img_int = np.full((64, 64, 4), (40, 40, 40, 255), np.uint8)

        class _Cache(_MemAtlasCache):
            def __init__(self, *_a, **_kw):
                super().__init__({fm.NODAMAGE: img_nd, fm.INTERIOR: img_int})

        verts = _two_tri_verts(
            ((0.10, 0.10), (0.25, 0.10), (0.10, 0.25)),  # bird (alpha 255)
            ((0.60, 0.60), (0.80, 0.60), (0.60, 0.80)),  # plain paint (alpha 0)
        )
        xf = (0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0)
        hood = carbin.Section(
            "hooda",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            [],
            verts,
            [carbin.SubSection("body", 0, 4, xf, [0, 1, 2, 3, 4, 5])],
        )
        cabin = carbin.Section(
            "interior",
            (0, 0, 0),
            (0, 0, 0),
            (1, 1, 1),
            [],
            verts,
            [carbin.SubSection("plastic", 0, 4, xf, [0, 1, 2])],
        )
        cf = cockpit.CockpitFit(
            wheel=None,
            static={"hooda": hood, "interior": cabin},
            eye=(0.0, 0.9, 0.2),
            offset=(0.0, 0.0, 0.0),
            offset_source="test",
            gauges={},
            needles={},
            calibration={},
            mirrors={},
            lod0_atlases=True,
        )
        place = forza2dsf.Placement(0.0, 0.0)
        lt = (decal_maco_template(), b"L" * 8)
        bonnet_s9 = bytes((4, 4, 0, 1))

        with tempfile.TemporaryDirectory() as td:
            car = SimpleNamespace(folder=Path(td), body=[], sections=[], factory_livery=False)
            out_int = copy.deepcopy(interior)
            with (
                mock.patch.object(ci, "_CockpitAtlasCache", _Cache),
                mock.patch.object(glass, "donor_library", return_value=SimpleNamespace(fresh=lambda _z: None)),
            ):
                rep = ci.convert_interior(
                    io.BytesIO(),
                    out_int,
                    car,
                    cf,
                    place,
                    b"\x12\x34\x56\x78",
                    (0.835, 0.703),
                    ci.CockpitOptions(cull=False, shell=False),
                    b"\x00\x00\x00\x01",
                    bonnet_skin=bonnet_s9,
                    log=lambda _m: None,
                    lights_template=lt,
                )

        self.assertIn("decals", rep)
        self.assertEqual(rep["decals"]["materials"], ["ext_body"])
        self.assertEqual(rep["decals"]["triangles"], {"ext_body": 1})
        drsp = child(child(out_int, "MDXN"), "DRSP")
        maco_names = [
            payload(io.BytesIO(), child(e, "MATX")).split(b"\0", 1)[0].decode("latin-1")
            for e in drsp.children
            if e.tag == "MACO"
        ]
        self.assertTrue(any("FORZA_Decal_ext_body" in n for n in maco_names), maco_names)
        # Verify both stride-32 hooda submodels (FORZA_Decal_ext_body + INTERIOR_PAINT) carry bonnet_s9.
        vx32 = [
            e
            for e in drsp.children
            if e.tag == "VXCK" and struct.unpack_from("<I", payload(io.BytesIO(), child(e, "VXHD")), 12)[0] == 32
        ]
        self.assertEqual(len(vx32), 1)
        vbuf = payload(io.BytesIO(), child(vx32[0], "VXDT"))
        self.assertEqual(len(vbuf), 6 * 32)
        for vi in range(6):
            self.assertEqual(vbuf[vi * 32 + 16 : vi * 32 + 20], bonnet_s9)


if __name__ == "__main__":
    unittest.main()
