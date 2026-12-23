"""Colour-pass selection and winding in physical DSF renders, without game files."""

import struct

import numpy as np

from dsfforza.convert import decal_shaders, lamp_shaders
from dsfforza.formats.chnk import Entry
from dsfforza.game import car_render as cr


def _leaf(tag, data):
    return Entry(tag, 0, len(data), 0, 0, None, payload=data)


def _pass(technique, *states):
    header = _leaf("MARH", struct.pack("<I36x", technique))
    return Entry("MARC", 0, 0, 0, 0, None, children=[header, *(_leaf("MARP", data) for data in states)])


def test_chassis_requires_agreeing_colour_passes():
    def culls(*passes):
        return cr._chassis_culls_backfaces(None, Entry("MACO", 0, 0, 0, 0, None, children=list(passes)))

    cw = lamp_shaders.marp_rs("rs_cullmode", lamp_shaders.RS_CULL_CW)
    reverse = lamp_shaders.marp_rs("rs_cullmode", lamp_shaders.RS_CULL_CCW)
    both = lamp_shaders.marp_rs("rs_cullmode", lamp_shaders.RS_CULL_NONE)
    first, *rest = sorted(lamp_shaders.COLOUR_PASSES)
    others = [_pass(t) for t in rest]
    shadows = [_pass(t, reverse) for t in (decal_shaders.CLEAN_DEPTH, decal_shaders.DAMAGED_DEPTH)]
    assert culls(_pass(first), *shadows, *others)
    assert culls(_pass(first, cw), *others)
    assert not culls(*others)
    assert not culls(_pass(first), _pass(first), *others)
    assert not culls(_pass(first), _pass(0), *others)
    for override in (both, reverse, lamp_shaders.marp_rs("rs_alphablendenable", 1)):
        assert not culls(_pass(first, override), *others)


def _material(kind, *, physical=True):
    mat = cr.Material(kind, None, np.ones(3))
    info = {"path": "car_Chassis.matxml", "cull_backfaces": True}
    cr._configure_vehicle_material(mat, bytes(8), info, "car_chassis", None, None, physical=physical)
    return mat


def test_physical_body_only():
    assert _material("textured").cull_backfaces
    assert not _material("textured", physical=False).cull_backfaces
    for kind in ("wheel", "glass", "interior", "paint", "trim"):
        assert not _material(kind).cull_backfaces


def test_liner_winding_overrides_normals_and_preserves_glass():
    front = np.array([[-1, -1, 0], [1, -1, 0], [0, 1, 0]], np.float32)
    # Near reverse liner, front panel behind it, then reverse glass above both.
    pos = np.stack([front[::-1] + (0, 0, 0.1), front, front[::-1] + (0, 0, 0.2)]).astype(np.float32)
    nrm = -cr._face_normals(pos)  # intentionally disagree with winding on both opaque faces
    mat = _material("textured")
    scene = cr.Scene(
        pos,
        nrm,
        np.zeros((3, 3, 2), np.float32),
        np.ones((3, 3), np.float32),
        np.array([0, 0, 1], np.int32),
        [mat, _material("glass")],
    )
    view = cr._View(scene, cr.Camera(0, 0, 0, eye=(0, 0, 2), look=(0, 0, -1)), 32, 32)
    frame = cr.rasterize(scene, view)
    centre = 16 * 32 + 16
    assert frame.tri[centre] == 1
    assert frame.depth[centre] == 0.5  # inverse depth, without the fallback normal-based bias
    assert any(centre in pixels[tri == 2] for pixels, tri in frame.layers)
    mat.cull_backfaces = False
    assert cr.rasterize(scene, view).tri[centre] == 0
