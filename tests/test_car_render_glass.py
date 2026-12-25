"""GLOBAL_Glass* pixel-shader texkill parity in car_render (GPCH 47/55/60/61/62/63)."""

from __future__ import annotations

import numpy as np

from dsfforza.convert import glass
from dsfforza.game import car_render as cr


def _quad_pos(z: float, half: float = 1.0) -> np.ndarray:
    a, b, c, d = (-half, -half, z), (half, -half, z), (half, half, z), (-half, half, z)
    return np.array([[a, b, c], [a, c, d]], dtype=np.float32)


def _quad_uv(u0: float, u1: float, v0: float, v1: float) -> np.ndarray:
    a, b, c, d = (u0, v0), (u1, v0), (u1, v1), (u0, v1)
    return np.array([[a, b, c], [a, c, d]], dtype=np.float32)


def _synthetic_glass_texture() -> np.ndarray:
    """128x256 uint8 RGBA texture mirroring 00122b77dffa1227 band-0 blue values."""
    w, h = 128, 256
    tex = np.zeros((h, w, 4), dtype=np.uint8)
    tex[:, :, 3] = 255
    # surface smear block: u 0..0.125, v 0..0.0625 -> B = 90 (linear 0.102 >= 0.01)
    tex[0:16, 0:16, :3] = (57, 139, 90)
    # exterior slots: u 0.135..0.994, v 0..0.25 -> B = 191 (linear 0.521 >= 0.01)
    tex[0:64, 17:128, :3] = (13, 233, 191)
    # crack / shard_dull / shard_bright (u 0..0.125, v 0.0625..0.25) stay B = 0 (< 0.01)
    tex[32:64, 0:8, 0] = 66  # crack red
    tex[16:32, 0:16, 0] = 13  # shard_dull
    tex[32:64, 8:16, 0] = 13  # shard_bright
    return tex


def _scene_with_quads(quads: list[tuple[float, tuple[float, float, float, float], int]], materials: list[cr.Material]):
    pos = np.concatenate([_quad_pos(z) for z, _, _ in quads], axis=0)
    uv = np.concatenate([_quad_uv(*rect) for _, rect, _ in quads], axis=0)
    nrm = np.broadcast_to(np.array([0.0, 0.0, 1.0], np.float32), pos.shape).copy()
    ao = np.ones((len(pos), 3), np.float32)
    mat = np.repeat(np.array([m for _, _, m in quads], np.int32), 2)
    return cr.Scene(pos, nrm, uv, ao, mat, materials)


def test_glass_texkill_discards_intact_overlay_and_keeps_surface():
    """Intact state-0 crack/shard overlay quads (tex.b == 0) are discarded before
    layer peeling so they neither darken the frame nor displace the surface quad."""
    tex = _synthetic_glass_texture()
    opaque = cr.Material("interior", None, np.array([0.4, 0.5, 0.6], np.float32))
    glass_mat = cr.Material("glass", tex, np.zeros(3, np.float32), glass_texkill=True)
    # Put three overlay layers (crack, shard_dull, shard_bright) IN FRONT of the surface
    # layer, with opaque backing behind all of them.
    full_scene = _scene_with_quads(
        [
            (0.0, (0.0, 1.0, 0.0, 1.0), 0),  # opaque backing (tris 0, 1)
            (0.2, glass.SMEAR_RECT, 1),  # surface smear (tris 2, 3)
            (0.4, (0.01, 0.05, 0.14, 0.22), 1),  # crack (tris 4, 5)
            (0.5, (0.01, 0.10, 0.07, 0.11), 1),  # shard_dull (tris 6, 7)
            (0.6, (0.07, 0.11, 0.14, 0.22), 1),  # shard_bright (tris 8, 9)
        ],
        [opaque, glass_mat],
    )
    surface_only = _scene_with_quads(
        [
            (0.0, (0.0, 1.0, 0.0, 1.0), 0),
            (0.2, glass.SMEAR_RECT, 1),
        ],
        [opaque, glass_mat],
    )
    cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 3.0), look=(0.0, 0.0, -1.0))
    view_full = cr._View(full_scene, cam, 32, 32)
    view_ref = cr._View(surface_only, cam, 32, 32)

    frame_full = cr.rasterize(full_scene, view_full, layers=2)
    frame_ref = cr.rasterize(surface_only, view_ref, layers=2)

    assert len(frame_full.layers) == 1
    seen_tris = set(frame_full.layers[0][1].tolist())
    assert seen_tris == {2, 3}, f"expected only surface tris 2/3, got {seen_tris}"

    for lighting in (cr.DAY, cr.DAY_LIT):
        col_full, alpha_full = cr.shade(full_scene, frame_full, lighting, shadow=False)
        col_ref, alpha_ref = cr.shade(surface_only, frame_ref, lighting, shadow=False)
        assert np.array_equal(col_full, col_ref)
        assert np.array_equal(alpha_full, alpha_ref)


def test_glass_texkill_srgb_threshold_boundary():
    """Threshold 0.01 applies after D3D9 sRGB decode (dwCaps 0x409008 & 0x8000):
    uint8 B=25 (linear 0.00972) is killed, uint8 B=26 (linear 0.01033) survives."""
    cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 3.0), look=(0.0, 0.0, -1.0))
    for tex, expect_alive in (
        (np.full((4, 4, 4), [0, 0, 25, 255], np.uint8), False),
        (np.full((4, 4, 4), [0, 0, 26, 255], np.uint8), True),
        (np.full((4, 4, 4), [0.0, 0.0, 0.09, 1.0], np.float32), False),
        (np.full((4, 4, 4), [0.0, 0.0, 0.11, 1.0], np.float32), True),
    ):
        mat = cr.Material("glass", tex, np.zeros(3, np.float32), glass_texkill=True)
        scene = _scene_with_quads([(0.2, (0.1, 0.9, 0.1, 0.9), 0)], [mat])
        frame = cr.rasterize(scene, cr._View(scene, cam, 16, 16))
        assert bool(frame.layers) is expect_alive


def test_glass_texkill_inactive_without_flag_or_texture():
    """Glass without glass_texkill (e.g. Forza glass) or without a texture is untouched."""
    zero_tex = np.zeros((4, 4, 4), np.uint8)
    cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 3.0), look=(0.0, 0.0, -1.0))
    for mat in (
        cr.Material("glass", zero_tex, np.zeros(3, np.float32), glass_texkill=False),
        cr.Material("glass", None, np.zeros(3, np.float32), glass_texkill=True),
    ):
        scene = _scene_with_quads([(0.2, (0.1, 0.9, 0.1, 0.9), 0)], [mat])
        frame = cr.rasterize(scene, cr._View(scene, cam, 16, 16))
        assert len(frame.layers) == 1
        assert len(frame.layers[0][0]) > 0


def test_vanilla_interior_glass_loads_texture_and_texkills_overlays():
    """When vanilla dngvehicles.sp is present, GLOBAL_Glass_LOD5 loads its texture
    with glass_texkill=True in both physical and studio interior loads, discarding
    state-0 crack/shard overlay blocks while preserving the smear surface."""
    from dsfforza.game import game_paths

    sp = game_paths.REPO_VANILLA / "Install" / "dngvehicles.sp"
    if not sp.is_file():
        return
    for physical in (False, True):
        scene = cr.load_scene(sp, 183, entry="interior", physical=physical)
        int_glass = [m for m in scene.materials if m.kind == "glass"]
        assert int_glass
        assert all(m.glass_texkill and m.texture is not None for m in int_glass)
        tex = int_glass[0].texture
        # Verify real GLASS_TEXTURE (00122b77dffa1227) kills crack/shard blocks and keeps smear
        mat = cr.Material("glass", tex, np.zeros(3, np.float32), glass_texkill=True)
        cam = cr.Camera(0.0, 0.0, 0.0, eye=(0.0, 0.0, 3.0), look=(0.0, 0.0, -1.0))
        for rect, expect_alive in (
            (glass.SMEAR_RECT, True),
            (glass.SLOTS["windscreen"], True),
            ((0.01, 0.05, 0.14, 0.22), False),  # crack
            ((0.01, 0.10, 0.07, 0.11), False),  # shard_dull
            ((0.07, 0.11, 0.14, 0.22), False),  # shard_bright
        ):
            s = _scene_with_quads([(0.2, rect, 0)], [mat])
            frame = cr.rasterize(s, cr._View(s, cam, 16, 16))
            assert bool(frame.layers) is expect_alive, rect
