"""The WebGL packet contract, using only synthetic geometry and car packages."""

import json
import math
import struct
import tempfile
from dataclasses import asdict
from pathlib import Path
from unittest import mock

import numpy as np
from tests.test_car_compression import _make_plain_car_sp

from dsfforza.build import car_compression
from dsfforza.convert import trims
from dsfforza.formats.vo3d import VO3D
from dsfforza.game import car_render as cr
from dsfforza.game import model_preview


def _scene() -> cr.Scene:
    shared = np.arange(24, dtype=np.uint8).reshape(2, 3, 4)
    wheel = np.array([[[32, 64, 128, 255]]], dtype=np.uint8)
    paint = cr.Paint((0.5, 0.25, 0.0), (0.125, 0.0, 0.25), power=7, bias=0.125, metallic=True)
    materials = [
        cr.Material("metallic", shared, np.array(paint.c2), packed=True, paint=paint),
        cr.Material("trim", shared, np.ones(3), packed=True),
        cr.Material("glass", None, np.zeros(3)),
        cr.Material("lights", wheel, np.ones(3)),  # unused after visibility filtering
        cr.Material("wheel", wheel, np.ones(3), alpha_test=True),
    ]
    mat = np.array([4, 0, 2, 1, 0], dtype=np.int32)
    pos = np.arange(45, dtype=np.float32).reshape(-1, 3, 3) - 25
    return cr.Scene(pos, -pos, pos[:, :, :2] / 4, pos[:, :, 2] / 64 + 0.5, mat, materials)


def _unpack(packet: bytes) -> tuple[dict, bytes]:
    (size,) = struct.unpack_from("<I", packet)
    assert size % 4 == 0
    header = packet[4 : 4 + size]
    assert header.rstrip(b" ").endswith(b"}")
    assert len(header) - len(header.rstrip(b" ")) < 4
    return json.loads(header), packet[4 + size :]


def test_model_preview_draw_ranges_and_texture_offsets():
    scene = _scene()
    with mock.patch.object(model_preview, "_load", return_value=(scene, [], None)):
        header, payload = _unpack(model_preview.pack(Path("vanilla.sp"), Path("car.sp")))
    assert header["bounds"] == [[-25, -24, -23], [17, 18, 19]]
    assert header["vertexCount"] == 15
    draws = header["materials"]
    assert [(m["kind"], m["first"], m["count"]) for m in draws] == [
        ("metallic", 0, 6),
        ("trim", 6, 3),
        ("glass", 9, 3),
        ("wheel", 12, 3),
    ]
    vertices = np.frombuffer(payload, "<f4", count=15 * 9).reshape(5, 3, 9)
    for group, source in enumerate([1, 4, 3, 2, 0]):
        np.testing.assert_array_equal(vertices[group, :, :3], scene.pos[source])
        np.testing.assert_array_equal(vertices[group, :, 3:6], scene.nrm[source])
        np.testing.assert_array_equal(vertices[group, :, 6:8], scene.uv[source])
        np.testing.assert_array_equal(vertices[group, :, 8], scene.ao[source])
    paint, trim, glass, wheel = draws
    assert paint["colour"] == paint["paint"]["c2"] == [0.5, 0.25, 0.0]
    assert paint["paint"]["c3"] == [0.125, 0.0, 0.25]
    assert (paint["paint"]["power"], paint["paint"]["bias"]) == (7, 0.125)
    assert paint["shading"] == asdict(cr.SHADING["metallic"])
    assert paint["packed"] and trim["packed"] and not wheel["packed"]
    assert wheel["alphaTest"] and not paint["alphaTest"]
    assert trim["paint"] is None and glass["texture"] is None
    end = vertices.nbytes
    assert paint["texture"] == trim["texture"] == {"offset": end, "width": 3, "height": 2}
    assert wheel["texture"] == {"offset": end + 24, "width": 1, "height": 1}
    assert payload[end:] == bytes(range(24)) + bytes([32, 64, 128, 255])


def test_model_preview_keeps_separate_transparent_submodels():
    scene = _scene()
    scene.mat[:] = [2, 1, 2, 1, 0]
    scene.trans_order = np.array([0, 1, 2, 1, -1])
    glass = scene.materials[2]
    glass.texture = scene.materials[1].texture
    glass.glass_texkill = True
    with mock.patch.object(model_preview, "_load", return_value=(scene, [], None)):
        header, _ = _unpack(model_preview.pack(Path("vanilla.sp"), Path("car.sp")))
    draws = header["materials"]
    assert [(d.get("layer"), d["first"], d["count"]) for d in draws] == [
        (None, 0, 3),
        (1, 3, 6),
        (0, 9, 3),
        (2, 12, 3),
    ]
    assert [d["glassTexkill"] for d in draws] == [False, False, True, True]


def test_model_preview_carbon_tangents_and_shared_weave():
    scene = _scene()
    scene.fibre = scene.pos.astype(np.float64) / 32
    scene.mat[4] = 1
    weave = np.arange(16, dtype=np.uint8).reshape(2, 2, 4)
    for i in (1, 4):
        mat = scene.materials[i]
        mat.kind = "textured"
        mat.trim = trims.Surface(-1, (0, 0, 0, 1), (0.1, 0, 0, -0.2), (0, 0, 0, 5), (0, 0.2, 0, 0.1), 0.15, 1)
        mat.weave = weave
    with mock.patch.object(model_preview, "_load", return_value=(scene, [], None)):
        header, payload = _unpack(model_preview.pack(Path("vanilla.sp"), Path("car.sp")))
    paint, a, glass, b = header["materials"]
    assert "weave" not in paint and "weave" not in glass
    assert a["texture"] == paint["texture"] and a["weave"] == b["weave"]
    assert a["trim"]["tint"][3] == -0.2 and b["trim"]["thread"] == [0, 0.2, 0, 0.1]
    # Only the three carbon triangles have tangents, in stable draw order.
    start = header["vertexCount"] * 9 * 4
    tangents = np.frombuffer(payload, "<f4", count=27, offset=start).reshape(3, 3, 3)
    np.testing.assert_array_equal(tangents, scene.fibre[[3, 4, 0]])
    assert a["texture"]["offset"] == start + tangents.nbytes
    assert a["weave"] == {"width": 2, "height": 2, "offset": start + tangents.nbytes + 24}
    assert payload[a["weave"]["offset"] :] == weave.tobytes() + bytes([32, 64, 128, 255])


def test_model_preview_keeps_special_material_parameters():
    scene = _scene()
    paint, trim, glass, _, wheel = scene.materials
    trim.kind = "trim_alpha"
    trim.trim = trims.Surface(0, (1, 0, 0, 0), (1, 0.5, 0, 0), (0, 0, 0, 1), (0, 0, 0, 0), 1, 1)
    glass.kind = "optics_refl"
    glass.optics = cr.Optics("refl", fresnel_power=8)
    wheel.kind = "textured"
    wheel.decal = wheel.paint_blend = True
    wheel.paint, wheel.program = paint.paint, "paint"
    wheel.paint_scale = 0.75
    with mock.patch.object(model_preview, "_load", return_value=(scene, [], None)):
        header, _ = _unpack(model_preview.pack(Path("vanilla.sp"), Path("car.sp")))
    _, grille, lens, decal = header["materials"]
    assert grille["kind"] == "trim_alpha" and grille["trim"]["tint"] == [1, 0.5, 0, 0]
    assert lens["kind"] == "optics_refl" and lens["optics"]["fresnel_power"] == 8
    assert decal["decal"]["paint_blend"] and decal["decal"]["paint_scale"] == 0.75
    assert decal["shading"] == asdict(cr.SHADING["metallic"])
    assert decal["paletteShading"]
    assert not grille["paletteShading"]
    wheel.shading = cr.Shading(1, 0.3, 0.75, 1, 0.5, 50, phong=True)
    assert model_preview._material(wheel)["shading"] == asdict(wheel.shading)
    assert not model_preview._material(wheel)["paletteShading"]


def test_model_preview_palette_preserves_entry_order_and_finish():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        plain, _, _ = _make_plain_car_sp(root)
        chunk = root / "car.sp"
        chunk.write_bytes(plain)
        assert model_preview._palette(chunk) == []
        params = [
            {"g_vec3TintColour2": (1, 0, 0), "g_vec3TintColour3": (0, 1, 0), "g_fresnelpower": 7},
            {
                "g_vec3TintColour2": (0, 0, 1),
                "g_vec3TintColour3": (0, 0, 1),
                "g_vec4TintColour1_Alpha": (0, 1, 0, -1.25),
            },
        ]
        palette = mock.Mock(children=params)
        with (
            mock.patch.object(model_preview.paint, "palette_set", return_value=palette),
            mock.patch.object(model_preview.paint, "spsp_params", side_effect=lambda _stream, entry: entry),
        ):
            red, blue = model_preview._palette(chunk)
        assert red["stripe"] is None and blue["stripe"] == [0, 0, 137]
        assert blue["paint"]["stripe"] == (0, 0, 0.25)
        assert red["swatch"] == [255, 0, 0] and blue["swatch"] == [0, 0, 255]
        assert red["paint"]["c3"] == (0, 1, 0) and red["paint"]["power"] == 7
        assert red["shading"] == asdict(cr.SHADING["paint"])
        assert blue["shading"] == asdict(cr.SHADING["metallic"])


def test_model_preview_raw_and_dsfz_use_the_same_garage_scene():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        plain, _, vanilla = _make_plain_car_sp(root, model_id=413, with_names=True)
        car = root / "car.sp"
        packets = []
        for source in (plain, car_compression.compress_car_sp(plain)):
            car.write_bytes(source)

            def load(archive, spool_id, *, entry, interior, physical):
                assert entry == "exterior"
                shared, chunk = archive
                assert shared == vanilla and chunk.read_bytes() == plain
                assert spool_id == 0 and not interior and not physical
                return _scene()

            with mock.patch.object(cr, "load_scene", side_effect=load) as loader:
                packets.append(model_preview.pack(vanilla, car))
            loader.assert_called_once()
            chunk = loader.call_args.args[0][1]
            assert chunk == car or not chunk.exists()
            assert car.read_bytes() == source
        assert packets[0] == packets[1]


def test_driver_eye_uses_absolute_target_height_and_parked_fov():
    v = VO3D(12, {433: 0.25, 434: 0.5, 435: -2, 436: 70}).build()
    with mock.patch("dsfforza.convert.cockpit.hierarchy.head_camera", return_value=((-0.4, 0.75, -0.1), None)):
        camera = model_preview._driver_eye(b"", v)
    assert camera["position"] == (-0.4, 0.75, -0.1)
    # A positive p433 looks toward model -X (screen right).
    assert math.isclose(camera["yaw"], math.atan2(0.25, -2))
    assert -math.sin(camera["yaw"]) < 0
    assert math.isclose(camera["pitch"], math.atan2(0.25, math.hypot(0.25, 2)))
    assert math.isclose(camera["hfov"], math.radians(70))
    assert math.isclose(camera["near"], 0.160428, abs_tol=1e-6)


def test_model_preview_cockpit_uses_only_driver_entry_for_raw_and_dsfz():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        plain, _, vanilla = _make_plain_car_sp(root, model_id=413, with_names=True)
        car = root / "car.sp"
        for source in (plain, car_compression.compress_car_sp(plain)):
            car.write_bytes(source)
            with (
                mock.patch.object(cr, "load_scene", return_value=_scene()) as loader,
                mock.patch.object(model_preview, "_driver_eye", return_value={"position": [0.4, 0.7, 0]}) as camera,
            ):
                header, _ = _unpack(model_preview.pack(vanilla, car, cockpit=True))
            assert header["driverEye"] == camera.return_value
            upvh, vo3d = camera.call_args.args
            assert struct.unpack_from("<I", upvh, 0x14)[0] == struct.unpack_from("<I", vo3d)[0] == 413
            assert loader.call_args.kwargs == {"entry": "interior", "interior": False, "physical": False}
            assert car.read_bytes() == source
