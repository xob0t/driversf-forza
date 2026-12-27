"""Offline checks for FH4's array-backed draws and worker-local reader caches."""

import hashlib
import math
import os
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import cutout, fh4_forzavista
from dsfforza.convert.fh4 import mesh as fh4_mesh
from dsfforza.convert.fh4 import parts, scene, wheels
from dsfforza.formats import carbin


def _mesh():
    rng = np.random.default_rng(17)
    xyz, nrm = rng.normal(size=(2, 3, 3))
    uv, uv1 = rng.normal(size=(2, 3, 2))
    xyz[0, 1], nrm[0, 2], uv1[1, 1] = -0.0, -0.0, -0.0
    return fh4_mesh._MeshPool((xyz, nrm, uv, uv1, None), np.zeros((3, 2), dtype=bool))


def test_clipped_badge_retains_numpy_scalar_sum():
    sections = {}
    mat = SimpleNamespace(name="badge", params=SimpleNamespace(shader_name="badge", parameters={}))
    ids = np.arange(3)
    decoded = np.eye(3), np.eye(3), 0, ids
    uv = np.array([[0.1, 0.2], [0.2, 0.4], [0.7, 0.9]])
    for coords in (uv.tolist(), list(map(tuple, uv))):
        sheets = SimpleNamespace(uv=Mock(return_value=coords))
        _, draw, _, _ = fh4_mesh.mesh_data(None, None, mat, "badge", 0, sheets, decoded=decoded)
        parts._add_mesh(sections, "body", 1, "cockpit_badge", draw, ids)
    parts._finish_sections(sections.values())
    body = sections["body"]
    wheels._apply_rake_pitch([body], [], [], {}, {}, 0.2, 0, 0.03)
    pool = body.lod_vertices
    assert type(pool[0].uv0[0]) is float
    assert type(pool[3].uv0[0]) is np.float64
    # Python 3.13's compensated float sum differs here by one ULP.
    pts = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)]
    solid = cutout._blend(pool[:3], pts, (0.09, 0.3))
    badge = cutout._blend(pool[3:], pts, (0.09, 0.3))
    assert solid.uv0[0].hex() == "0x1.27ef9db22d0e5p-2"
    assert badge.uv0[0].hex() == "0x1.27ef9db22d0e6p-2"
    assert badge.uv1 == badge.uv0


def test_chunk_offsets_backing_and_binary64_pitch():
    sections = {}
    mesh = _mesh()
    xyz, nrm, uv, uv1, _ = carbin.pool_arrays(mesh)
    indices = np.array([2, 0, 1])
    parts._add_mesh(sections, "body", 1, "chrome", mesh, indices, exhaust=True)
    body = sections["body"]
    assert body.lod_vertices[2].position == tuple(xyz[2])
    parts._add_mesh(sections, "body", 4, "chrome", mesh, indices, lid_bind=("hood",))
    parts._add_mesh(sections, "body", 0, "chrome", mesh, indices, assembly="hoodliner")
    assert body.lod_vertices[3].position == tuple(xyz[0])
    parts._finish_sections([body])
    assert [type(s) for s in body.subsections] == [parts.ExhaustDraw, parts.LidSection, fh4_forzavista.DrivingSection]
    assert [s.indices for s in body.subsections] == [[2, 0, 1], [5, 3, 4], [2, 0, 1]]
    original = body.lod_vertices
    pose = 0.21, -0.34, math.cos(-0.09), math.sin(-0.09)
    wheels._pitch_sections([body, body], *pose, set())
    points = [wheels._pitch_point(p, *pose) for p in xyz.tolist()]
    normals = [wheels._pitch_vector(n, *pose[2:]) for n in nrm.tolist()]
    for pool, count in ((body.lod_vertices, 2), (body.lod0_vertices, 1)):
        arrays = carbin.pool_arrays(pool)
        for actual, expected in zip(arrays[:4], (points, normals, uv, uv1), strict=True):
            assert actual.tobytes() == np.tile(expected, (count, 1)).tobytes()
        assert arrays[4] is None
        assert pool[-1] == carbin.Vertex(points[-1], tuple(uv[-1]), tuple(uv1[-1]), normals[-1])
        assert pool._items is None
    assert mesh._items is original._items is None
    assert carbin.pool_arrays(original)[0].tobytes() == xyz.tobytes() * 2


def test_dial_identity_before_and_after_pitch():
    sections = {}
    uv = np.arange(6).reshape(3, 2)
    for dial in (None, uv):
        parts._add_mesh(sections, "interior", 0, "interior", _mesh(), np.arange(3), dial=dial)
    parts._finish_sections(sections.values())
    sec = sections["interior"]
    sub = sec.subsections[-1]
    for theta in (0, 0.03):
        wheels._apply_rake_pitch([], [sec], [], {}, {}, 0.2, 0, theta)
        _, _, traced = sub.dial_trace(sec.lod0_vertices, 0, sub.indices, sub.indices)
        np.testing.assert_array_equal(traced, uv[None])


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Dir/Item", data)


def _library(stack, cars, name):
    archive = stack.enter_context(zipfile.ZipFile(cars / f"{name}.zip"))
    return scene.Library(stack, cars, archive, {"MaterialInstance": type("Material", (), {})}, name)


class WorkerCaches(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.addCleanup(scene._reader_code.cache_clear)

    def test_lazy_overlay_and_car_lifetime(self):
        cars = self.root / "cars"
        _write(cars / "_library/Materials.zip", b"base")
        _write(cars / "_library/Materials_pri_45.zip", b"overlay")
        _write(self.root / "_library/shaderspg/objects.zip", b"shader")
        _write(cars / "A.zip", b"a")
        _write(cars / "B.zip", b"b")
        key = "game:/media/cars/_library/materials/dir/item"
        with patch.object(zipfile, "ZipFile", wraps=zipfile.ZipFile) as opened:
            with ExitStack() as stack:
                first = _library(stack, cars, "A")
                assert first.read("Game:/Media/Cars/A/Dir/Item") == b"a"
                assert opened.call_count == 1
                assert first.read(key) == b"overlay"
                assert opened.call_count == 3
            (cars / "A.zip").unlink()
            with ExitStack() as stack:
                second = _library(stack, cars, "B")
                assert second.read(key) == b"overlay"
                assert opened.call_count == 4
                with self.assertRaises(KeyError):
                    second.read("game:/media/cars/a/dir/item")
                assert second.read("game:/media/_library/shaderspg/objects/dir/item") == b"shader"
                assert opened.call_count == 5
            (cars / "B.zip").unlink()
        assert all(archive.fp is None for lib in (first, second) for archive in lib.handles.values())

    def test_temporary_media_cleanup_needs_no_cache_clear(self):
        with TemporaryDirectory() as tmp:
            cars = Path(tmp) / "cars"
            _write(cars / "Car.zip", b"car")
            _write(cars / "_library/Textures.zip", b"texture")
            with ExitStack() as stack:
                lib = _library(stack, cars, "Car")
                assert lib.read("game:/media/cars/_library/textures/dir/item") == b"texture"
        assert not Path(tmp).exists()

    def test_added_replaced_and_removed_overlay(self):
        cars = self.root / "cars"
        _write(cars / "Car.zip", b"car")
        _write(cars / "_library/Materials.zip", b"base")
        overlay = cars / "_library/Materials_pri_45.zip"

        def read():
            with ExitStack() as stack:
                return _library(stack, cars, "Car").read("game:/media/cars/_library/materials/dir/item")

        assert read() == b"base"
        _write(overlay, b"overlay")
        assert read() == b"overlay"
        stamp = overlay.stat().st_mtime_ns
        _write(overlay, b"updated")
        os.utime(overlay, ns=(stamp, stamp + 2_000_000_000))
        assert read() == b"updated"
        _write(overlay, b"replacement")
        assert read() == b"replacement"
        overlay.unlink()
        assert read() == b"base"

    def test_explicit_mount_overrides_shared_entry(self):
        cars = self.root / "cars"
        _write(cars / "Car.zip", b"car")
        _write(cars / "_library/Materials.zip", b"shared")
        key = "game:/media/cars/_library/materials/dir/item"
        with ExitStack() as stack:
            lib = _library(stack, cars, "Car")
            assert lib.read(key) == b"shared"
            archive, _ = lib.index["game:/media/cars/car/dir/item"]
            lib.mount(archive, "cars/_library/Materials")
            assert lib.read(key) == b"car"

    def test_switching_roots_keeps_live_overlays_isolated(self):
        a, b = (self.root / root / "cars" for root in ("one", "two"))
        for cars in (a, b):
            _write(cars / "Car.zip", b"car")
            _write(cars.parent / "_library/Textures.zip", cars.parent.name.encode())
        key = "game:/media/_library/textures/dir/item"
        with ExitStack() as stack:
            first, second = (_library(stack, cars, "Car") for cars in (a, b))
            assert first.read(key) == b"one"
            assert second.read(key) == b"two"
            assert first.read(key) == b"one"
        (b.parent / "_library/Textures.zip").unlink()

    def test_verify_once_and_rebind_classes(self):
        scene._reader_code.cache_clear()
        path = self.root / "_ref/ForzaTech-extraction-tools/scripts/carbin_importer.py"
        path.parent.mkdir(parents=True)
        classes = (
            "BinaryStream",
            "Tag",
            "Bundle",
            "Modelbin",
            "ShaderParameter",
            "CarRenderModel11",
            "MaterialInstance",
        )
        source = "".join(f"class {name}:\n    def deserialize(self, stream): pass\n" for name in classes)
        path.write_bytes(source.encode())
        with patch.object(scene, "REPO", self.root):
            with self.assertRaises(ValueError):
                scene.reader()
            with patch.object(scene, "READER", hashlib.sha256(source.encode()).hexdigest()):
                first = scene.reader()
                first["open"] = object()
                first["MaterialInstance"].deserialize = None
                second = scene.reader()
                assert scene._reader_code.cache_info().hits == 1
                with patch.object(scene, "READER", "wrong pin"), self.assertRaises(ValueError):
                    scene.reader()
                path.write_bytes(source.encode() + b"\n")
                with self.assertRaises(ValueError):
                    scene.reader()
                path.unlink()
                with self.assertRaises(FileNotFoundError):
                    scene.reader()
        assert "open" not in second
        assert first["Modelbin"] is not second["Modelbin"]
        assert second["MaterialInstance"].deserialize is not None
