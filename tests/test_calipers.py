"""Source eligibility, UPVH wheel uprights and DSF panel binding without game assets."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from tests.test_rear_wheel_part import _host, _leaf, _payload

from dsfforza.convert import decals
from dsfforza.convert.forza2dsf import calipers, hubs
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.formats import carbin, chnk, upvh


def _section():
    zero = (0.0, 0.0, 0.0)
    s = carbin.Section("caliperLF", zero, zero, zero)
    for p, uv in zip([zero, (1, 0, 0), (0, 1, 0), (0, 0, 1)], [(0, 0), (1, 0), (0, 1), (1, 1)], strict=True):
        s.lod0_vertices.append(carbin.Vertex(p, uv, (0, 0), (1, 0, 0)))
    s.subsections.append(carbin.SubSection("caliper", 0, 4, (0, 1, 0, 1) * 2, [0, 1, 2, 1, 2, 3]))
    return s


def test_geometry():
    s = _section()
    assert calipers._has_geometry(s)
    s.subsections[0].indices *= 4
    assert not calipers._has_geometry(s)
    s.subsections[0].indices = [0, 1, 2]
    assert not calipers._has_geometry(s)


def test_sources():
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        db = folder / "gamedb.slt"
        with closing(sqlite3.connect(db)) as conn:
            conn.executescript("""
                CREATE TABLE Data_Car (Id,MediaName,CaliperRGBFront);
                CREATE TABLE List_UpgradeBrakes (Ordinal,IsStock,FrontBrakeTypeID,RearBrakeTypeID);
                CREATE TABLE List_BrakeType (BrakeTypeID, PartName);
                INSERT INTO Data_Car VALUES (12,'MEDIA',66051);
                INSERT INTO List_UpgradeBrakes VALUES (12,0,2,2),(12,1,2,1);
                INSERT INTO List_BrakeType VALUES (1,'Drum'),(2,'Rotor_Steel');
            """)
        for filename in calipers.FILES.values():
            (folder / filename).write_bytes(b"invalid")
        assert calipers.read_corner(folder / calipers.FILES["LF"], "LF") is None
        stamp = folder / "brake_source.json"
        stamp.write_text("{")
        assert calipers.load(folder, "media", db) == ({}, None)
        stamp.write_text(json.dumps({"files": ["rotorLF_LOD0.carbin"]}))
        assert calipers.load(folder, "media", db) == ({}, None)
        stamp.write_text(json.dumps({"files": [calipers.FILES[k] for k in ["LF", "LR", "RR"]]}))
        s = _section()
        with mock.patch.object(carbin, "parse_full", return_value=mock.Mock(complete=True, sections=[s])):
            assert calipers.read_corner(folder / calipers.FILES["LF"], "RF") is None
            assert calipers.load(folder, "media", db) == ({"LF": s}, 66051)


def _with_drsp(vehc, *entries):
    drsp = chnk.Entry("DRSP", 0, 0, 2, 4, None, children=list(entries))
    vehc.children.append(chnk.Entry("MDXN", 0, 0, 2, 4, None, children=[drsp]))


def test_hub_parts():
    full, ext = _host()
    for vehc in (full, ext):
        _with_drsp(vehc)
    node = chnk.child(chnk.child(full, "NONR"), "UPVH")
    data = bytearray(node.payload)
    # The rear-wheel fixture numbers wheels by table index. Vanilla's
    # first wheel is the right one on both axles.
    for i, role in enumerate((28, 27, 30, 29)):
        struct.pack_into("<H", data, upvh.HEADER_SIZE + i * upvh.RECORD_SIZE + 10, role)
    node.payload = bytes(data)
    before = upvh.parse(node.payload)
    result = hubs.install(None, full, ext, None, calipers.FILES, b"test")
    h = upvh.parse(node.payload)
    assert set(result) == set(calipers.FILES)
    assert h.table("wheels") == before.table("wheels")
    assert h.lod_links()[:4] == before.lod_links()
    assert len(h.lod_links()) == 8
    assert len({m.slot for m in result.values()}) == 4
    for i, corner in enumerate(("RF", "LF", "RR", "LR")):
        mount = result[corner]
        upright, wheel = h.records[i * 2 : i * 2 + 2]
        assert upright.role == (156, 155, 158, 157)[i]
        assert upright.subtree == 2 and upvh.parents(h)[wheel.index] == upright.index
        assert wheel.wheel == mount.wheel == i
        assert h.table("hinges")[upright.hinge][:16] == h.table("wheels")[i][:16]
        assert upright.uid == upvh.modl_part_uids(_payload(full, "MODL"))[mount.full]
        assert h.lod_links()[upright.lod_link][1] == upvh.modl_part_uids(_payload(ext, "MODL"))[mount.exterior]
        assert upright.raw[3] == 0x2D and upright.raw[5:7] == b"\x12\xf0"
    assert hubs.install(None, full, ext, None, calipers.FILES, b"test") == {}


def test_capability():
    full, ext = _host()
    for vehc in (full, ext):
        _with_drsp(vehc)

    def required():
        stream = io.BytesIO()
        chnk.write_chunk(stream, None, [full, ext])
        return hubs.needs_runtime(stream.getvalue())

    assert not required()
    assert hubs.install(None, full, ext, None, ["LF"], b"test")
    assert not required()
    assert hubs.install(None, full, ext, None, ["RR"], b"next")
    assert required()
    node = chnk.child(chnk.child(full, "NONR"), "UPVH")
    raw = bytearray(node.payload)
    r = next(r for r in upvh.parse(raw).records if r.role == 158)
    struct.pack_into("<H", raw, upvh.HEADER_SIZE + r.index * upvh.RECORD_SIZE + 8, 3)
    node.payload = bytes(raw)
    assert not required()


def test_native_material_and_draws():
    s = _section()
    s.subsections[0].material = "badge"
    mount = hubs.Hub(1, 7, 8, 20, 6)
    brakes = calipers.Brakes({"LF": s}, {"LF": mount}, {"LF": (0.75, -0.25, 1.5)}, 0.125, 0xFF123456)
    art = decals.Plan()
    pixels = bytes((16, 32, 48, 77)) * 16
    with (
        mock.patch.object(calipers.fm, "texture_path", return_value=Path("nodamage_LOD0.xds")),
        mock.patch.object(calipers.fm, "AtlasCache") as atlas,
        mock.patch.object(calipers.fm, "shader_settings", return_value={"caliper": {"PaintScale": 0.25}}),
        mock.patch.object(decals, "pack", return_value=b"packed") as pack,
    ):
        atlas.return_value.get.return_value = (4, 4, pixels)
        calipers.plan(art, Path(), brakes)
        assert pack.call_args.args[1].tobytes() == pixels
    assert calipers.tint(None) == (178 / 255,) * 3
    family, spec = art.materials["caliper"]
    assert art.textures[family] == b"packed"
    assert spec.clip == -1 and spec.mode == (0.25, 0, 0, 0)
    assert spec.tint == (18 / 255, 52 / 255, 86 / 255, 0)
    assert spec.gloss == (0, 128, 0, 0)
    uid = b"material"
    installed = SimpleNamespace(materials={decals.PREFIX + "caliper": uid})
    binding = SimpleNamespace(decals=art.routes, installed=installed)
    for exterior, part, mask in [(False, mount.full, 4), (True, mount.exterior, 2)]:
        builder = Builder(b"test", layout={uid: (32, 5)})
        lods = {0: {mask: [], 8: []}}
        calipers.add_parts(builder, lods, mask, binding, brakes, exterior=exterior)
        assert lods[0][mask] == lods[part][mask] == builder.subs
        assert len(builder.subs) == 1 and not lods[0][8]
        data = builder.buffers[32]
        panel = np.ndarray((4, 4), np.uint8, data, 16, (32, 1))
        assert np.all(panel == [7, 8, 0, 1])
        xyz = np.ndarray((4, 3), "<i2", data, 0, (32, 2)) / 4096
        assert np.array_equal(xyz[0], [0.875, -0.25, 1.5])
        assert np.array_equal(xyz[1:] - xyz[0], np.diag([-1, 1, -1]))
        assert builder.indices == [0, 1, 2, 1, 2, 3]


def test_budget():
    original = {"decals": {"mips_skipped": {"nodamage": 1}}, "chase_cabin": {"cabin": "whole cockpit cabin"}}
    candidate = {**original, "decals": {"mips_skipped": {"nodamage": 1, calipers.FAMILY: 2}}}
    assert calipers.needs_comparison(candidate)
    assert calipers.keeps_detail(candidate, original)
    assert not calipers.keeps_detail({**candidate, "chase_cabin": {"cabin": "chase ring"}}, original)
    assert not calipers.keeps_detail({**candidate, "brake_rotors": {"front": 12}}, original)
    candidate["decals"]["mips_skipped"]["nodamage"] = 2
    assert not calipers.keeps_detail(candidate, original)


def test_vertex_bindings():
    full, _ = _host()
    vertex = _leaf("VXDT", bytes((7, 8, 9, 10, 7, 8, 1, 1)))
    vdcl = struct.pack("<9I", 2, 8, 4, 2, 0, 9, 4, 2, 0)
    buf = chnk.Entry(
        "VXCK", 0, 0, 2, 4, None, children=[_leaf("VXHD", struct.pack("<QII", 0, 1, 8)), _leaf("VDCL", vdcl), vertex]
    )
    _with_drsp(full, buf)
    table = np.tile(np.arange(256, dtype=np.uint8), (2, 1))
    table[0, 7], table[1, 8] = 9, 10
    hubs._rebind(None, [full], table)
    assert vertex.payload == bytes((7, 8, 9, 10, 9, 10, 1, 1))
