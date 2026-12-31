"""Unit tests for single-sided detachable panel back-face linings (`damage/panel_backing.py`)."""

from __future__ import annotations

import math
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np

from dsfforza.convert.damage import panel_backing
from dsfforza.convert.damage.core import LAYOUT, POSITION_UNITS
from dsfforza.convert.damage.host import Panel
from dsfforza.convert.damage.inner_core import UV_SUBFRAME
from dsfforza.convert.dsf_common import CHROME, GLASS, PAINT, PAINT_LOD1, TRIM, TRIM_LOD1
from dsfforza.convert.forza2dsf.builder import Builder


def _pack_stride32_verts(
    p0: np.ndarray,
    p1: np.ndarray,
    nrm: np.ndarray,
    s9: tuple[int, int, int, int],
    sky: float = 0.75,
) -> bytes:
    n = len(p0)
    raw = bytearray(n * 32)
    o9, o5, o12 = LAYOUT[32]
    b0, b1 = panel_backing._encode_normals_u8(nrm)
    for i in range(n):
        off = i * 32
        struct.pack_into(
            "<4h",
            raw,
            off,
            int(round(p0[i, 0] * POSITION_UNITS)),
            int(round(p0[i, 1] * POSITION_UNITS)),
            int(round(p0[i, 2] * POSITION_UNITS)),
            int(round(sky * POSITION_UNITS)),
        )
        struct.pack_into("<4e", raw, off + 8, 0.5, 0.5, 0.9, 0.1)
        raw[off + o9 : off + o9 + 4] = bytes(s9)
        raw[off + o5 : off + o5 + 4] = bytes((int(b0[i]), int(b1[i]), 128, 128))
        struct.pack_into("<3e", raw, off + o12, float(p1[i, 0]), float(p1[i, 1]), float(p1[i, 2]))
    return bytes(raw)


def _decode_s5_normal(buf: bytearray, stride: int, o5: int, v_idx: int) -> tuple[float, float, float]:
    off = v_idx * stride + o5
    b0, b1 = buf[off], buf[off + 1]
    a0 = b0 / 255.0 * 2.0 * math.pi - math.pi
    a1 = b1 / 255.0 * 2.0 * math.pi - math.pi
    return (math.sin(a0) * math.sin(a1), math.cos(a0), math.sin(a0) * math.cos(a1))


def _make_dmg(role_by_pair: dict[tuple[int, int], int]) -> SimpleNamespace:
    panels = {pair: Panel(pair, [], i + 1, role) for i, (pair, role) in enumerate(role_by_pair.items())}
    return SimpleNamespace(panels=panels, report={})


class TestPanelBackfaces(unittest.TestCase):
    def test_single_sided_detachable_panel_emits_exact_lockstep_backface(self) -> None:
        # Unbacked single-sided bonnet (role 4) quad facing +Y with non-trivial s12 crush tilt
        # so s5 damage normal deltas must be non-trivial (not 128, 128).
        builder = Builder(b"\x10\x20\x30\x40")
        p0 = np.array(
            [
                [-0.5, 0.90, 1.0],
                [-0.5, 0.90, 1.8],
                [+0.5, 0.90, 1.8],
                [+0.5, 0.90, 1.0],
            ],
            dtype=np.float64,
        )
        # Tilt the front edge up +0.25 m on crush to rotate the face normal noticeably.
        p1 = np.array(
            [
                [-0.5, 0.90, 1.0],
                [-0.5, 1.15, 1.5],
                [+0.5, 1.15, 1.5],
                [+0.5, 0.90, 1.0],
            ],
            dtype=np.float64,
        )
        # Geometric winding (0, 1, 2) and (0, 2, 3): (p1-p0)x(p2-p0) = (0,0,0.8)x(1,0,0.8) = (0, +0.8, 0) -> +Y!
        nrm = np.tile(np.array([[0.0, 1.0, 0.0]], dtype=np.float64), (4, 1))
        s9 = (1, 2, 0, 1)
        sub = builder.add_flat(PAINT, _pack_stride32_verts(p0, p1, nrm, s9), [0, 1, 2, 0, 2, 3])
        dmg = _make_dmg({(1, 2): 4})
        panel_subs = {(1, 2): [sub]}

        counts = panel_backing.append_panel_backfaces(dmg, builder, panel_subs, mask=4, exterior=False)
        self.assertEqual(counts["panels"], 1)
        self.assertEqual(counts["source_tris"], 2)
        self.assertEqual(counts["emitted_tris"], 2)
        self.assertEqual(len(panel_subs[(1, 2)]), 2)

        back = panel_subs[(1, 2)][1]
        self.assertEqual(back.material, TRIM)
        self.assertEqual(back.stride, 28)
        self.assertEqual(back.flag, 5)
        self.assertEqual(back.index_count, 6)

        buf28 = builder.buffers[28]
        o9_28, o5_28, o12_28 = LAYOUT[28]
        b_idx = builder.indices[back.first_index : back.first_index + back.index_count]
        self.assertEqual(b_idx, [0, 2, 1, 0, 3, 2])

        # Verify exact (p0, s9, s12), sky=0.09, B==0 UV_SUBFRAME, flipped normal -Y, and non-trivial s5 delta.
        any_delta = False
        for i in range(4):
            gv = back.base_vertex + i
            off28 = gv * 28
            off32 = (sub.base_vertex + i) * 32
            # Byte-identical p0 int16 coordinates
            self.assertEqual(buf28[off28 : off28 + 6], builder.buffers[32][off32 : off32 + 6])
            # Exact sky == 0.09
            sky_i16 = struct.unpack_from("<h", buf28, off28 + 6)[0]
            self.assertAlmostEqual(sky_i16 / POSITION_UNITS, 0.09, places=3)
            # UV0 strictly inside verified B==0 UV_SUBFRAME rect
            u, v = struct.unpack_from("<2e", buf28, off28 + 8)
            self.assertTrue(UV_SUBFRAME[0] <= u <= UV_SUBFRAME[1])
            self.assertTrue(UV_SUBFRAME[2] <= v <= UV_SUBFRAME[3])
            # Identical s9
            self.assertEqual(tuple(buf28[off28 + o9_28 : off28 + o9_28 + 4]), s9)
            # Byte-identical s12 float16
            self.assertEqual(buf28[off28 + o12_28 : off28 + o12_28 + 6], builder.buffers[32][off32 + 24 : off32 + 30])
            # Flipped normal == -Y
            nx, ny, nz = _decode_s5_normal(buf28, 28, o5_28, gv)
            self.assertLess(ny, -0.98)
            self.assertAlmostEqual(nx, 0.0, places=2)
            self.assertAlmostEqual(nz, 0.0, places=2)
            # Check s5 normal delta updated
            d0, d1 = buf28[off28 + o5_28 + 2], buf28[off28 + o5_28 + 3]
            if d0 != 128 or d1 != 128:
                any_delta = True
        self.assertTrue(any_delta, "Expected non-trivial s5 normal deltas for crushed tilted hood")

        # Verify exterior=True emits TRIM_LOD1 on mask=2.
        b_ext = Builder(b"\x10\x20\x30\x41")
        sub_ext = b_ext.add_flat(PAINT_LOD1, _pack_stride32_verts(p0, p1, nrm, s9), [0, 1, 2, 0, 2, 3])
        ps_ext = {(1, 2): [sub_ext]}
        c_ext = panel_backing.append_panel_backfaces(dmg, b_ext, ps_ext, mask=2, exterior=True)
        self.assertEqual(c_ext["emitted_tris"], 2)
        self.assertEqual(ps_ext[(1, 2)][1].material, TRIM_LOD1)

    def test_already_backed_double_sided_panel_emits_zero_backfaces(self) -> None:
        # Outer hood at y=0.90 facing +Y + inner hoodliner 12 mm below at y=0.888 facing -Y.
        builder = Builder(b"\x11\x22\x33\x44")
        p0_top = np.array([[-0.5, 0.90, 1.0], [-0.5, 0.90, 1.8], [+0.5, 0.90, 1.8], [+0.5, 0.90, 1.0]])
        p0_bot = np.array([[-0.5, 0.888, 1.0], [-0.5, 0.888, 1.8], [+0.5, 0.888, 1.8], [+0.5, 0.888, 1.0]])
        n_up = np.tile(np.array([[0.0, 1.0, 0.0]]), (4, 1))
        n_dn = np.tile(np.array([[0.0, -1.0, 0.0]]), (4, 1))
        s9 = (1, 2, 0, 1)
        outer = builder.add_flat(PAINT, _pack_stride32_verts(p0_top, p0_top, n_up, s9), [0, 1, 2, 0, 2, 3])
        # Opposite winding (0, 2, 1) / (0, 3, 2) -> geometric normal -Y!
        liner = builder.add_flat(PAINT, _pack_stride32_verts(p0_bot, p0_bot, n_dn, s9), [0, 2, 1, 0, 3, 2])
        dmg = _make_dmg({(1, 2): 4})
        panel_subs = {(1, 2): [outer, liner]}

        # Even if liner is in exclude_sub_uids (like vista hoodliner), it still backs outer!
        counts = panel_backing.append_panel_backfaces(
            dmg, builder, panel_subs, mask=4, exterior=False, exclude_sub_uids={liner.uid}
        )
        self.assertEqual(counts["emitted_tris"], 0)
        self.assertEqual(len(panel_subs[(1, 2)]), 2)

        # Deep 80 mm hoodliner with totally different triangulation (1 big quad behind a 4x4 grid of
        # small outer hood tris) must STILL emit 0 redundant back-faces via exact inward raycast!
        b_deep = Builder(b"\x11\x22\x33\x45")
        pts_grid = []
        idx_grid = []
        for ix in range(4):
            for iz in range(4):
                x0, x1 = -0.4 + 0.2 * ix, -0.4 + 0.2 * (ix + 1)
                z0, z1 = 1.0 + 0.2 * iz, 1.0 + 0.2 * (iz + 1)
                base = len(pts_grid)
                pts_grid.extend([[x0, 0.90, z0], [x0, 0.90, z1], [x1, 0.90, z1], [x1, 0.90, z0]])
                idx_grid.extend([base, base + 1, base + 2, base, base + 2, base + 3])
        p0_g = np.asarray(pts_grid, dtype=np.float64)
        n_g = np.tile(np.array([[0.0, 1.0, 0.0]]), (len(p0_g), 1))
        outer_g = b_deep.add_flat(PAINT, _pack_stride32_verts(p0_g, p0_g, n_g, s9), idx_grid)
        # Single giant liner quad 80 mm below at y=0.82 facing -Y.
        p0_liner = np.array([[-0.5, 0.82, 0.9], [-0.5, 0.82, 1.9], [+0.5, 0.82, 1.9], [+0.5, 0.82, 0.9]])
        liner_big = b_deep.add_flat(PAINT, _pack_stride32_verts(p0_liner, p0_liner, n_dn, s9), [0, 2, 1, 0, 3, 2])
        ps_deep = {(1, 2): [outer_g, liner_big]}
        c_deep = panel_backing.append_panel_backfaces(
            dmg, b_deep, ps_deep, mask=4, exterior=False, exclude_sub_uids={liner_big.uid}
        )
        self.assertEqual(c_deep["emitted_tris"], 0)

    def test_bvh_and_python_raycast_parity_with_same_facing_occluder(self) -> None:
        # Three parallel slabs at y=0.90 (+Y outer), y=0.85 (+Y same-facing inner sheet), y=0.80 (-Y backing):
        # First hit from y=0.90 along -Y is y=0.85 (same-facing!) -> NOT backed by an opposing face.
        # First hit from y=0.85 along -Y is y=0.80 (opposing!) -> BACKED!
        def quad(y: float, *, flip: bool) -> np.ndarray:
            v = np.array([[-0.5, y, 0.0], [-0.5, y, 1.0], [0.5, y, 1.0], [0.5, y, 0.0]], dtype=np.float64)
            idx = np.array([[0, 2, 1], [0, 3, 2]] if flip else [[0, 1, 2], [0, 2, 3]])
            return v[idx]

        tris = np.concatenate([quad(0.90, flip=False), quad(0.85, flip=False), quad(0.80, flip=True)], axis=0)
        cr = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        nrms = cr / np.linalg.norm(cr, axis=1, keepdims=True)
        cents = tris.mean(axis=1)

        m_bvh = panel_backing._find_unbacked_mask(cents[:4], nrms[:4], tris, nrms)
        m_py = ~panel_backing._first_hit_opposing_python(cents[:4], -nrms[:4], tris, nrms)
        np.testing.assert_array_equal(m_bvh, m_py)
        # y=0.90 hits same-facing y=0.85 first -> unbacked (True); y=0.85 hits opposing y=0.80 first -> backed (False).
        np.testing.assert_array_equal(m_bvh, [True, True, False, False])

    def test_gloss_prefix_without_underscore_is_eligible(self) -> None:
        builder = Builder(b"\x41\x42\x43\x44")
        gloss0 = b"gloss000"
        gloss_bad = b"glossbad"
        builder.layout[gloss0] = (32, 5)
        builder.layout[gloss_bad] = (32, 5)
        textures = SimpleNamespace(installed=SimpleNamespace(materials={"gloss0": gloss0, "gloss_bad": gloss_bad}))
        p0 = np.array([[0.0, 0.9, 1.0], [0.0, 0.9, 1.4], [0.4, 0.9, 1.4]])
        n_up = np.tile(np.array([[0.0, 1.0, 0.0]]), (3, 1))
        s9 = (1, 2, 0, 1)
        sub_ok = builder.add_flat(gloss0, _pack_stride32_verts(p0, p0, n_up, s9), [0, 1, 2])
        sub_bad = builder.add_flat(gloss_bad, _pack_stride32_verts(p0 + 1.0, p0 + 1.0, n_up, s9), [0, 1, 2])
        dmg = _make_dmg({(1, 2): 4})
        ps = {(1, 2): [sub_ok, sub_bad]}
        counts = panel_backing.append_panel_backfaces(dmg, builder, ps, mask=4, exterior=False, textures=textures)
        self.assertEqual(counts["source_tris"], 1)
        self.assertEqual(counts["emitted_tris"], 1)

    def test_excludes_non_structural_materials_non_backing_roles_and_shadow_or_lit_tris(self) -> None:
        builder = Builder(b"\x21\x22\x23\x24")
        lights_uid = b"lights00"
        decal_uid = b"decal000"
        chassis_uid = b"chassis0"
        builder.layout[lights_uid] = (32, 5)
        builder.layout[decal_uid] = (32, 5)
        builder.layout[chassis_uid] = (28, 5)
        textures = SimpleNamespace(
            installed=SimpleNamespace(
                materials={"chassis": chassis_uid, "lights": lights_uid, "decal.badge": decal_uid}
            )
        )

        p0 = np.array([[0.0, 0.9, 1.0], [0.0, 0.9, 1.4], [0.4, 0.9, 1.4]])
        n_up = np.tile(np.array([[0.0, 1.0, 0.0]]), (3, 1))
        s9 = (1, 2, 0, 1)
        s9_lit = (1, 2, 1, 1)

        # Glass (flag 7), chrome, lights, decal, lit lamp vertex on PAINT: ALL must emit 0 backfaces.
        glass_sub = builder.add_flat(GLASS, bytes(3 * 28), [0, 1, 2])
        chrome_sub = builder.add_flat(CHROME, _pack_stride32_verts(p0, p0, n_up, s9), [0, 1, 2])
        lights_sub = builder.add_flat(lights_uid, _pack_stride32_verts(p0, p0, n_up, s9), [0, 1, 2])
        decal_sub = builder.add_flat(decal_uid, _pack_stride32_verts(p0, p0, n_up, s9), [0, 1, 2])
        lit_paint_sub = builder.add_flat(PAINT, _pack_stride32_verts(p0, p0, n_up, s9_lit), [0, 1, 2])

        # Non-backing roles (chassis 38, front structure 37, headlight 50): must emit 0 backfaces.
        paint_38 = builder.add_flat(PAINT, _pack_stride32_verts(p0, p0, n_up, (0, 0, 0, 1)), [0, 1, 2])
        paint_37 = builder.add_flat(PAINT, _pack_stride32_verts(p0, p0, n_up, (0, 1, 0, 1)), [0, 1, 2])
        paint_50 = builder.add_flat(PAINT, _pack_stride32_verts(p0, p0, n_up, (5, 9, 0, 1)), [0, 1, 2])

        dmg = _make_dmg({(1, 2): 4, (0, 0): 38, (0, 1): 37, (5, 9): 50})
        panel_subs = {
            (1, 2): [glass_sub, chrome_sub, lights_sub, decal_sub, lit_paint_sub],
            (0, 0): [paint_38],
            (0, 1): [paint_37],
            (5, 9): [paint_50],
        }
        counts = panel_backing.append_panel_backfaces(
            dmg, builder, panel_subs, mask=4, exterior=False, textures=textures
        )
        self.assertEqual(counts["emitted_tris"], 0)

        # Mask 1 (shadow) and unsupported masks (e.g. kind 1 interior) must emit 0 backfaces.
        unbacked_door = builder.add_flat(PAINT, _pack_stride32_verts(p0, p0, n_up, (3, 4, 0, 1)), [0, 1, 2])
        dmg_door = _make_dmg({(3, 4): 31})
        ps_door = {(3, 4): [unbacked_door]}
        self.assertEqual(panel_backing.append_panel_backfaces(dmg_door, builder, ps_door, mask=1, exterior=False), {})
        self.assertEqual(panel_backing.append_panel_backfaces(dmg_door, builder, ps_door, mask=64, exterior=False), {})
        self.assertEqual(len(ps_door[(3, 4)]), 1)

    def test_chunks_beyond_65535_vertices_and_mock_safety(self) -> None:
        # Build a synthetic panel with 70,000 unique vertices (> 65,535) across 23,334 unbacked triangles.
        builder = Builder(b"\x31\x32\x33\x34")
        n_tris = 23_500  # 70,500 distinct vertices (> 65,535)
        n_v = n_tris * 3
        p0 = np.zeros((n_v, 3), dtype=np.float64)
        # Lay triangles along X and Z so none are degenerate and none oppose each other.
        ti = np.arange(n_tris, dtype=np.float64)
        gx = (ti % 200) * 0.01 - 1.0
        gz = (ti // 200) * 0.01 - 1.0
        p0[0::3, 0], p0[0::3, 1], p0[0::3, 2] = gx, 0.9, gz
        p0[1::3, 0], p0[1::3, 1], p0[1::3, 2] = gx, 0.9, gz + 0.008
        p0[2::3, 0], p0[2::3, 1], p0[2::3, 2] = gx + 0.008, 0.9, gz + 0.008

        raw = bytearray(n_v * 28)
        o9, _, o12 = LAYOUT[28]
        raw_p0 = np.ndarray((n_v, 3), dtype="<i2", buffer=raw, offset=0, strides=(28, 2))
        raw_p0[:] = np.rint(p0 * POSITION_UNITS).astype("<i2")
        s9_v = np.ndarray((n_v, 4), dtype=np.uint8, buffer=raw, offset=o9, strides=(28, 1))
        s9_v[:] = (2, 3, 0, 1)
        s12_v = np.ndarray((n_v, 3), dtype="<f2", buffer=raw, offset=o12, strides=(28, 2))
        s12_v[:] = p0.astype("<f2")
        del raw_p0, s9_v, s12_v

        # Split source across two submodels (each <= 65,535 verts) on the same panel.
        half_t = n_tris // 2
        half_v = half_t * 3
        sub1 = builder.add_flat(TRIM, bytes(raw[: half_v * 28]), list(range(half_v)))
        sub2 = builder.add_flat(TRIM, bytes(raw[half_v * 28 :]), list(range(n_v - half_v)))
        dmg = _make_dmg({(2, 3): 5})
        panel_subs = {(2, 3): [sub1, sub2]}

        counts = panel_backing.append_panel_backfaces(dmg, builder, panel_subs, mask=4, exterior=False)
        self.assertEqual(counts["emitted_tris"], n_tris)
        added = panel_subs[(2, 3)][2:]
        self.assertGreaterEqual(len(added), 2, "Expected chunking into >=2 submodels past 65,535 vertices")
        for s in added:
            idx = builder.indices[s.first_index : s.first_index + s.index_count]
            self.assertLessEqual(max(idx), 0xFFFF)

        # Mock() safety
        self.assertEqual(panel_backing.append_panel_backfaces(Mock(), Mock(), {}, mask=4), {})
        self.assertEqual(panel_backing.append_panel_backfaces(Mock(), Mock(), Mock(), mask=4), {})


if __name__ == "__main__":
    unittest.main()
