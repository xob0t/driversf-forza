"""FH4 buffer decoding and rake must preserve the scalar reader's binary64 results."""

import math
import struct
import unittest
from copy import copy
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np

from dsfforza.convert.fh4 import mesh, reader, wheels
from dsfforza.formats import carbin


class Modelbin:
    """Offline stand-in for the dynamically loaded class with real packed buffers."""

    def process_mesh(self, draw):
        raise AssertionError(f"unexpected fallback for {draw.name}")


class Draw:
    name = "packed"
    start_index_location = 1
    index_count = 6
    base_vertex_location = 2
    vertex_layout_id = 0
    vertex_buffer_indices_length = 2
    vertex_buffer_indices = (Obj(id=7, offset=3), Obj(id=8, offset=1))
    bone_index = 1
    material_id = 0
    morph_weights_count = 0
    uv_transforms = tuple(((i - 0.2, i + 1.3), (i + 0.1, -i - 0.7)) for i in range(5))
    scale = (1.7, -0.9, 3.4, 0)
    translate = (2.3, 0.4, -1.8, 0)


def _model(pos, nrm, stride, model_type=Modelbin):
    model = model_type()
    model.weights = None
    model.scale_x = -2.5
    model.materials = [Obj(name="paint")]
    model.transform = [[1, 0.2, 0.3, 0], [0.6, -1, 0.8, 0], [0.7, 0.3, 1, 0], [0.9, -1, 0.1, 1]]
    bone = [[0.9, 0.1, 0.5, 0], [-0.7, 0.8, 0.2, 0], [0.5, 1, 0.4, 0], [0, -0.2, 0.6, 1]]
    model.skeleton = Obj(bones=[None, Obj(transform=bone)])
    indices = struct.pack("<7" + ("H" if stride == 2 else "I"), 0, 4, 1, 3, 3, 1, 4)
    model.index_buffer = Obj(length=7, stride=stride, stream=memoryview(indices))
    elements = {
        "POSITION0": Obj(format=pos, input_slot=0),
        "TANGENT0": Obj(format=24, input_slot=1),
        "NORMAL0": Obj(format=nrm, input_slot=0),
        "COLOR0": Obj(format=28, input_slot=0),
        **{f"TEXCOORD{i}": Obj(format=35, input_slot=1) for i in range(5)},
    }
    model.vertex_layouts = [Obj(elements=elements)]
    geometry, uvs = [], []
    for i in range(7):
        p = struct.pack("<4h", -32768, 999 * i, 32767, -1111 * i) if pos == 13 else struct.pack("<3f", i, -1.2, i / 7)
        n = struct.pack("<2h", 1234 * i, -32768) if nrm == 37 else struct.pack("<4e", 0.25, i / 7, -0.9, 29)
        geometry.append(p + n + bytes([i, 127, 255, 5]))
        uvs.append(b"skip" + b"".join(struct.pack("<2H", i * j, 65535 - i - j) for j in range(5)))
    model.vertex_buffers = {
        7: Obj(length=7, stride=len(geometry[0]), stream=memoryview(b"abc" + b"".join(geometry))),
        8: Obj(length=7, stride=len(uvs[0]), stream=memoryview(b"z" + b"".join(uvs))),
    }
    return model


def _exact(actual, expected):
    assert np.asarray(actual).tobytes() == np.asarray(expected).tobytes()


def _pinned_model():
    try:
        return reader()["Modelbin"]
    except FileNotFoundError as exc:
        raise unittest.SkipTest("optional pinned FH4 reader unavailable") from exc


def test_pinned_reader_parity():
    model_type = _pinned_model()
    for pos, nrm, stride in [(13, 37, 2), (6, 10, 4), (13, 10, 4)]:
        model, draw = _model(pos, nrm, stride, model_type), Draw()
        _, faces, xyz, normals, start, _ = model.process_mesh(draw)
        uvs, colors = model.uvs, model.colors
        model.process_mesh = Mock(side_effect=AssertionError("did not use packed buffers"))
        points, directions, first, indices = mesh.decode(model, draw, -0.3)
        expected = np.asarray(xyz)[:, [0, 2, 1]] * (-1, 1, 1)
        expected[:, 0] -= 0.3
        _exact(points, expected)
        _exact(directions, np.asarray(normals)[:, [0, 2, 1]] * (-1, 1, 1))
        assert first == start == 1
        _exact(indices, np.asarray(faces, dtype=np.int64).ravel())
        _exact(model.uvs, uvs)
        _exact(model.colors, colors)


def _morph(count, model_type=Modelbin, *, padding=0, layout=(13, 37, 2)):
    model, draw = _model(*layout, model_type), Draw()
    draw.morph_weights_count = count
    draw.morph_data_buffer_id = 9
    model.weights = [0.7, -1 / 3, 1.2]
    stride = 2 * count * 8 + padding
    # The draw covers IDs 1..4, starting at buffer vertex 3 after the base offset.
    # Even with a larger stride the reader consumes consecutive half4s from there.
    stream = bytearray(7 * stride)
    for i in range(4 * 2 * count):
        struct.pack_into("<4e", stream, 3 * stride + 8 * i, (i + 1) / 11, -i / 7, (3 - i) / 5, (i + 1) % 3)
    model.morph_data_buffers = {9: Obj(format=10, stride=stride, stream=memoryview(stream))}
    return model, draw


def test_pinned_reader_weighted_morph_parity():
    model_type = _pinned_model()
    for count in (1, 2, 3):
        for scale in (0.275, -2.5):
            for padding, layout in [(0, (13, 37, 2)), (8, (6, 10, 4))]:
                model, draw = _morph(count, model_type, padding=padding, layout=layout)
                model.scale_x = scale
                model.weights[1] = scale / count
                expected = mesh._reference_decode(model, draw, -0.3)
                uvs, colors = model.uvs, model.colors
                model.process_mesh = Mock(side_effect=AssertionError("weighted draw fell back"))
                for actual, reference in zip(mesh.decode(model, draw, -0.3), expected, strict=True):
                    _exact(actual, reference)
                _exact(model.uvs, uvs)
                _exact(model.colors, colors)


def test_morph_cache_tracks_mutable_weights_and_scale():
    model, draw = _morph(3)
    original = mesh.decode(model, draw)
    assert mesh.decode(model, draw) is original
    model.weights[0] += 1
    reweighted = mesh.decode(model, draw)
    model.scale_x *= -1
    mirrored = mesh.decode(model, draw)
    for i in (0, 1):
        assert not np.array_equal(original[i], reweighted[i])
        assert not np.array_equal(reweighted[i], mirrored[i])
    model.weights = []
    unweighted = mesh.decode(model, draw)
    plain = mesh.decode(model, Draw())
    for i in (0, 1):
        _exact(unweighted[i], plain[i])


def test_cache_restores_channels_and_distinguishes_poses():
    model, draw = _model(13, 37, 2), Draw()
    result = mesh.decode(model, draw)
    points, normals, start, indices = result
    assert start == 1 and indices.tolist() == [3, 2, 0, 2, 3, 0]
    assert len(points) == len(normals) == 4
    for array in (points, normals, indices):
        with np.testing.assert_raises(ValueError):
            array.flat[0] = 0
    original = np.array(model.uvs)
    other = copy(draw)
    other.uv_transforms = draw.uv_transforms[::-1]
    mesh.decode(model, other)
    assert not np.array_equal(original, model.uvs)
    assert mesh.decode(model, draw)[0] is points
    _exact(model.uvs, original)
    _exact(mesh.decode(model, draw, 2)[0][:, 0], points[:, 0] + 2)
    model.transform[3][0] += 1
    moved = mesh.decode(model, draw)[0]
    assert not np.array_equal(moved, points)
    model.skeleton.bones[1].transform[3][1] -= 1
    assert not np.array_equal(mesh.decode(model, draw)[0], moved)
    assert mesh.decode(_model(13, 37, 2), draw)[0] is not points


def _assert_fallback(model, draw):
    model.process_mesh = Mock(return_value=("ref", [(0, 1, 2)], [(1, 2, 3)] * 3, [(0, 0, 1)] * 3, 0, False))
    for _ in range(2):
        assert mesh.decode(model, draw)[0][0].tolist() == [-1, 3, 2]
    assert model.process_mesh.call_count == 2


def test_invalid_morph_fallback():
    model, draw = _morph(1)
    model.morph_data_buffers[9].format = 13
    _assert_fallback(model, draw)
    model, draw = _morph(2)
    buf = model.morph_data_buffers[9]
    buf.stream = buf.stream[:-1]
    _assert_fallback(model, draw)
    # The backing buffer is long enough, but the reader's selected slice is not.
    model, draw = _morph(2)
    model.morph_data_buffers[9].stride -= 1
    _assert_fallback(model, draw)
    model, draw = _morph(1)
    model.scale_x = 0
    _assert_fallback(model, draw)
    for index in (-1, 3):
        model, draw = _morph(3)
        struct.pack_into("<e", model.morph_data_buffers[9].stream, -2, index)
        _assert_fallback(model, draw)
    model, draw = _morph(1, layout=(6, 10, 4))
    model.weights[0] = 1
    buf = model.morph_data_buffers[9]
    # Cancel the first vertex's half-precision normal exactly.
    struct.pack_into("<4e", buf.stream, 3 * buf.stride + 8, -0.25, -3 / 7, 0.9, 0)
    _assert_fallback(model, draw)


def test_fallback_for_vertex_ids_beyond_declared_length():
    model = _model(13, 37, 2)
    model.vertex_buffers[7].length = 4
    # With no optional channels, _channel only broadcasts defaults and never
    # writes the oversized slice that would otherwise expose the bad ID.
    elements = model.vertex_layouts[0].elements
    del elements["COLOR0"]
    for i in range(5):
        del elements[f"TEXCOORD{i}"]
    _assert_fallback(model, Draw())


def test_fallback_for_missing_buffers_unsupported_inputs_and_mutable_mocks():
    morph, unexpected, missing = (_model(6, 10, 4) for _ in range(3))
    morph.weights = (0.5,)
    weighted = Draw()
    weighted.morph_weights_count = 1
    unexpected.vertex_layouts[0].elements["TEXCOORD2"].format = 28
    del missing.vertex_layouts[0].elements["NORMAL0"]
    for model, draw in [(morph, weighted), (unexpected, Draw()), (missing, Draw()), (Obj(), Obj())]:
        _assert_fallback(model, draw)


def test_pitch_sections_matches_scalar_for_both_pools_and_shared_sections():
    rng = np.random.default_rng(171)
    verts = [
        carbin.Vertex(tuple(p), (0, 1), (1, 0), tuple(n), b"xyz") for p, n in rng.normal(size=(512, 2, 3)).tolist()
    ]
    for theta in (-0.031, 0.074):
        sec = Obj(lod_vertices=verts[:300], lod0_vertices=verts[300:], subsections=[])
        c, s = math.cos(theta), math.sin(theta)
        pose = 0.531, -0.71, c, s
        wheels._pitch_sections([sec, sec], *pose, set())
        for v, out in zip(verts, sec.lod_vertices + sec.lod0_vertices, strict=True):
            _exact(out.position, wheels._pitch_point(v.position, *pose))
            _exact(out.normal, wheels._pitch_vector(v.normal, c, s))
            assert (out.uv0, out.uv1, out.extra) == (v.uv0, v.uv1, v.extra)
