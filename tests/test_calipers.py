"""Source eligibility, UPVH wheel uprights and DSF panel binding without game assets."""

from __future__ import annotations

import io
import json
import sqlite3
import struct
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from tests.test_decals import _template
from tests.test_lamp_shaders import _container
from tests.test_rear_wheel_part import _host, _leaf, _payload

from dsfforza.build import dsfcar, port_car
from dsfforza.convert import decal_shaders, decals
from dsfforza.convert.forza2dsf import calipers, hubs, wheels
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.formats import carbin, chnk, dds, upvh
from dsfforza.formats.forzazip import ForzaZip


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


def test_shadow_only_corner_has_no_upright():
    s = _section()
    for material in ("ghost", "geoShadowBrake", "shadowMap", "SMask", "dropShadowBrake"):
        s.subsections[0].material = material
        assert not calipers._has_geometry(s)
    visible = _section().subsections[0]
    s.subsections.append(visible)
    assert calipers._has_geometry(s)
    assert list(calipers._drawn_subsections(s)) == [visible]


def test_disabled_paths_leave_host_untouched():
    defaults = {"textures": "replace", "brake_calipers": True, "brake_rotors": True, "skip_full": False}
    for key, value in (
        ("textures", None),
        ("brake_calipers", False),
        ("brake_rotors", False),
        ("brake_rotors", "none"),
        ("skip_full", True),
    ):
        opts = SimpleNamespace(**{**defaults, key: value})
        assert calipers.prepare(None, None, None, None, None, opts, None, None, None, None) is None


def test_rotor_only_cache_refreshes_once():
    with tempfile.TemporaryDirectory() as temp:
        cache = Path(temp)
        source = SimpleNamespace(game="FM4", path="pack.zip")
        folder = cache / "fm4" / "MEDIA"
        folder.mkdir(parents=True)
        rotors = sorted(port_car.forza2dsf.ROTOR_CARBINS.values())
        stamp = {"path": source.path, "wanted": rotors, "files": rotors}
        (folder / port_car.BRAKE_STAMP).write_text(json.dumps(stamp))
        with zipfile.ZipFile(cache / source.path, "w") as pack:
            pack.writestr("cars/media/stripped_other_caliperLF_LOD0.carbin", b"stripped")
            pack.writestr("cars/media/extra/other_caliperLF_LOD0.carbin", b"nested")
            pack.writestr("cars/media/other_caliperRF_LOD1.carbin", b"coarse")
            for filename in rotors + list(calipers.FILES.values()):
                pack.writestr("cars/media/other_" + filename.upper(), filename.encode())
        archive = ForzaZip(cache / source.path)
        with mock.patch.object(port_car, "open_car_zip", return_value=(archive.zip, archive, "cars/media/")) as opened:
            expected = sorted(rotors + list(calipers.FILES.values()))
            for _ in range(2):
                assert sorted(port_car.extract_brakes(source, "MEDIA", cache, log=lambda _: None)) == expected
            opened.assert_called_once_with(source)
        for filename in expected:
            assert (folder / filename).read_bytes() == filename.encode()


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
        data = stream.getvalue()
        needs = hubs.needs_runtime(data)
        assert (hubs.CAPABILITY in dsfcar.shader_requirements(data)) == needs
        assert bool(dsfcar._shader_problems(data, [])) == needs
        assert not dsfcar._shader_problems(data, [hubs.CAPABILITY])
        return needs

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


def test_caliper_sky():
    # Front-facing plane above the upright. The stationary arch blocks
    # the same rays on every turn, even when the wheel blocks them too.
    empty = np.empty((0, 3, 3))
    roof = np.array([[[-10, 1, -10], [10, 1, -10], [0, 1, 10]]], float)
    p = np.zeros((3, 3))
    n = np.array([[0, 1, 0], [0, -1, 0], [0, 1, 0]])
    np.testing.assert_array_equal(calipers._sky(p, n, empty, empty), [1, 0, 1])
    np.testing.assert_array_equal(calipers._sky(p, n, roof, roof), [0, 0, 0])
    np.testing.assert_array_equal(calipers._sky(p, n, roof[:, ::-1], empty), [1, 0, 1])
    spin = calipers._sky(p, n, empty, roof)
    assert 0 < spin[0] == spin[2] < 1 and spin[1] == 0
    with mock.patch("dsfforza._accel.body_sky_bvh_create", return_value=None):
        np.testing.assert_array_equal(calipers._sky(p, n, empty, roof), spin)
        invalid = np.full_like(roof, np.nan)
        np.testing.assert_array_equal(calipers._sky(p, n, invalid, np.vstack((invalid, roof))), spin)


def test_caliper_off_axis_ray():
    # For two samples the second phase is half a turn. Its origin and
    # direction must both rotate into the wheel frame.
    with mock.patch.object(calipers, "_hits", side_effect=lambda _, o, _d: np.zeros(len(o), bool)) as hits:
        calipers._sky(np.array([[0.1, 0.15, -0.05]]), np.array([[0.0, 1.0, 0.0]]), [], [], rays=2)
    _, origins, directions = hits.call_args_list[0].args
    _, turned, rays = hits.call_args_list[1].args
    np.testing.assert_allclose(turned[1], origins[1] * [1, -1, -1])
    np.testing.assert_allclose(rays[1], directions[1] * [1, -1, -1], atol=1e-15)


def test_caliper_wheel_frame():
    # Offset centre and unequal axial/radial scales. A blur disc and
    # other LODs must never seal the gaps between the spokes.
    s = _section()
    sub = s.subsections[0]
    sub.material = "rim"
    for material, lod in ((calipers.fm.WHEEL_BLUR_TECHNIQUE, 0), ("shadow", 0), ("rim", 1)):
        s.subsections.append(carbin.SubSection(material, lod, 4, sub.uv_transform, [0, 1, 2]))
    tri = calipers._wheel_triangles([s], 0, (2, 3, 1, 2, 3))
    assert tri.shape == (2, 3, 3)
    np.testing.assert_array_equal(tri[0], [[2, -6, 9], [0, -6, 9], [2, -3, 9]])


def test_each_upright_uses_its_own_arch():
    # One shared wheel model, four independent body frames. Even on the
    # right, the tyre offset in the outboard frame must have the same sign.
    corners = ("LF", "RF", "LR", "RR")
    sections = {k: _section() for k in corners}
    brakes = calipers.Brakes(sections, dict.fromkeys(corners), {}, 0.125, None)
    arches = mock.Mock()
    arches.frames.return_value = [np.full((1, 3, 3), i) for i in range(4)]
    with mock.patch.object(calipers, "_sky") as sky:
        calipers.bake(brakes, "both", arches, [], 1, (1, 1, 0, 0, 0))
    for i, call in enumerate(sky.call_args_list):
        points, normals, fixed, _ = call.args
        sign = -1 if corners[i][0] == "L" else 1
        np.testing.assert_array_equal(points[1], [0.125 + sign, 0, 0])
        np.testing.assert_array_equal(normals[1], [sign, 0, 0])
        np.testing.assert_array_equal(fixed[0], i)
    assert set(brakes.skies) == {id(sec.lod0_vertices) for sec in sections.values()}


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
    arches = wheels.WheelArches((), (((0, 0, 0), -1), ((0, 0, 0), 1)))
    calipers.bake(brakes, "front", arches, [], 1, (1, 1, 0, 0, 0))
    pos, nrm, *_ = carbin.pool_arrays(s.lod0_vertices)
    turn = (-1, 1, -1)
    expected = calipers._sky(pos * turn, nrm * turn, pos[s.subsections[0].tri_array()] * turn, np.empty((0, 3, 3)))
    for exterior, part, mask in [(False, mount.full, 4), (True, mount.exterior, 2)]:
        builder = Builder(b"test", layout={uid: (32, 5)})
        lods = {0: {mask: [], 8: []}}
        calipers.add_parts(builder, lods, mask, binding, brakes, exterior=exterior)
        assert lods[0][mask] == lods[part][mask] == builder.subs
        assert len(builder.subs) == 1 and not lods[0][8]
        data = builder.buffers[32]
        np.testing.assert_array_equal(np.ndarray(4, "<i2", data, 6, (32,)) / 4096, expected)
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
    assert calipers.keeps_detail(candidate, original, rotor_mode=True)
    assert not calipers.keeps_detail({**candidate, "chase_cabin": {"cabin": "chase ring"}}, original, rotor_mode=True)
    assert not calipers.keeps_detail({**candidate, "brake_rotors": {"front": 12}}, original, rotor_mode=True)
    candidate["decals"]["mips_skipped"]["nodamage"] = 2
    assert not calipers.keeps_detail(candidate, original, rotor_mode=True)


def test_crowded_cabin_retries_plain_rotors():
    baseline = {"chase_cabin": {"cabin": "LOD 1"}, "brake_rotors_crowded_cabin": True}
    trial = {**baseline, "brake_calipers": {"LF": {}}}
    assert calipers.needs_comparison(trial)
    assert not calipers.keeps_detail(trial, baseline, rotor_mode=True)
    assert calipers.keeps_detail(trial, baseline, rotor_mode="plain")


def _paired_build(*, reference_over=False, crowded=False, probes=1):
    car = SimpleNamespace(name="TEST", body=[SimpleNamespace(subsections=[SimpleNamespace(lod=1)])])
    args = SimpleNamespace(
        lods=None,
        exterior_lod=None,
        no_cockpit=False,
        no_chase_cabin=False,
        vehc_name=None,
        share_host_uids=True,
        textures="replace",
        glass_links=None,
        damage=None,
        probe_attempts=probes,
    )
    calls = []

    def convert(_stream, full, _exterior, _car, _dims, opts, **_kwargs):
        calls.append((opts.full_only, opts.brake_calipers, opts.brake_rotors))
        if opts.brake_calipers:
            opts.retry_cache["modified_panels"] = True
        else:
            assert "modified_panels" not in opts.retry_cache
        full["over"] = reference_over and not opts.brake_calipers
        report = {"chase_cabin": {"cabin": "chase ring"}, "brake_rotors": {"mode": opts.brake_rotors}}
        if opts.brake_calipers:
            report["brake_calipers"] = {"LF": {}}
        if crowded and opts.brake_rotors is True:
            report.update(brake_rotors_crowded_cabin=True, chase_cabin={"cabin": "LOD 1"})
        return report

    def check(entry, _kind, *_args):
        return {}, ["over"] if entry.get("over") else []

    with (
        mock.patch.object(port_car.clone_vehicle, "make_clones", side_effect=lambda *_: [{}, {}, {}]),
        mock.patch.object(port_car.dsf_materials, "shared_macos"),
        mock.patch.object(port_car.cockpit, "vsct_rig"),
        mock.patch.object(port_car.forza2dsf, "convert", convert),
        mock.patch.object(port_car, "_apply_post_convert", return_value={}),
        mock.patch.object(port_car, "check_entry", check),
        mock.patch.object(calipers, "settle"),
        mock.patch.object(calipers, "restore_artwork") as restore,
    ):
        clones, report = port_car.build_car(None, [], 1, 2, car, None, args, {}, {1: 1}, lambda _: None)
    assert not clones[0]["over"]
    return calls, report, restore.call_count


def test_paired_build_rechecks_full_probe_and_discards_comparison():
    calls, report, restored = _paired_build(probes=2)
    assert calls == [(True, True, True), (False, True, True), (False, False, True)]
    assert restored == 1 and len(report["attempts"]) == 1
    assert report["attempts"][0]["brake_calipers"] == ["LF"]
    assert report["brake_calipers"] == {"LF": {}}


def test_paired_build_keeps_fitting_trial_when_reference_is_larger():
    calls, report, restored = _paired_build(reference_over=True)
    assert calls == [(False, True, True), (False, False, True)]
    assert not restored and len(report["attempts"]) == 1
    assert report["brake_calipers"] == {"LF": {}}


def test_paired_build_preserves_crowded_cabin_retry():
    calls, report, restored = _paired_build(crowded=True)
    assert calls == [(False, True, True), (False, False, True), (False, False, "plain")]
    assert restored == 1 and "brake_calipers" not in report
    assert report["brake_rotors"]["mode"] == "plain"
    assert report["chase_cabin"]["cabin"] == "chase ring"


def test_badge_alias():
    s = _section()
    s.subsections[0].material = "brake_badge"
    brakes = calipers.Brakes({"LF": s}, {}, {}, 0, None)
    art = decals.Plan()
    art.materials["brake_badge"] = ("nodamage", decals.spec("brake_badge", {}))
    with (
        mock.patch.object(calipers.fm, "texture_path", return_value=Path("nodamage_LOD0.xds")),
        mock.patch.object(calipers.fm, "AtlasCache") as atlas,
        mock.patch.object(calipers.fm, "shader_settings", return_value={}),
        mock.patch.object(decals, "pack", return_value=b"packed"),
    ):
        atlas.return_value.get.return_value = (4, 4, bytes(64))
        calipers.plan(art, Path(), brakes)
    alias = art.routes[id(s.subsections[0])].name
    assert art.materials["brake_badge"][0] == "nodamage"
    family, spec = art.materials[alias]
    assert family == calipers.FAMILY and spec.clip == 0.5
    uids = set(decal_shaders.UIDS.values())
    for kind in (0, 2):
        maco = decals._maco(io.BytesIO(), _template(), bytes(8), alias, b"T" * 8, spec, kind == 2)
        assert upvh._check_decal_maco(None, kind, decals.PREFIX + alias, maco, uids, uids) == ([], [])


def test_restore_artwork():
    def texture(uid, data):
        return _container("TEXC", [_leaf("UIDC", uid), _leaf("DXTC", data)])

    def full(*textures):
        return _container("VEHC", [_container("MDXN", [_container("DRSP", list(textures))])])

    art, part = b"A" * 8, b"C" * 8
    large = dds.dds_file(bytes((20, 50, 90, 170)) * 256, 16, 16)
    tiny = dds.dds_file(bytes(256), 8, 8)
    old = full(texture(art, large))
    artwork, caliper = texture(art, tiny), texture(part, large)
    new = full(artwork, caliper)
    before = {"decals": {"uids": {"nodamage": art.hex()}, "bytes": {"nodamage": len(large)}}}
    after = {
        "decals": {
            "uids": {"nodamage": art.hex(), calipers.FAMILY: part.hex()},
            "bytes": {"nodamage": len(tiny), calipers.FAMILY: len(large)},
            "mips_skipped": {"nodamage": 1, calipers.FAMILY: 1},
        }
    }

    def check(_):
        return ["VEHC read size exceeded"] if chnk.child(caliper, "DXTC").payload == large else []

    calipers.restore_artwork(new, after, old, before, check, lambda _: None)
    assert chnk.child(artwork, "DXTC").payload == large
    assert after["decals"]["mips_skipped"] == {calipers.FAMILY: 2}
    assert after["decals"]["bytes"]["nodamage"] == len(large)
    assert not check(new)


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


def test_settle_each_axle_and_only_its_own_vertices():
    full, exterior = _host()
    report = {
        "RF": {"wheel": 0, "slot": 2, "model": 3, "centre": (-0.76, -0.125, 1.37)},
        "LR": {"wheel": 3, "slot": 8, "model": 9, "centre": (0.76, 0.0625, -1.37)},
    }
    vertices = []
    for vehc in (full, exterior):
        buf = bytearray(96)
        for i, panel in enumerate([(2, 3), (8, 9), (2, 9)]):
            struct.pack_into("<BB", buf, 32 * i + 16, *panel)
        vertices.append(_leaf("VXDT", bytes(buf)))
        _with_drsp(
            vehc,
            _container(
                "VXCK",
                [
                    _leaf("VXHD", struct.pack("<QII", 0, 3, 32)),
                    _leaf("VDCL", struct.pack("<13I", 3, 0, 4, 1, 0, 1, 4, 8, 0, 9, 4, 2, 0)),
                    vertices[-1],
                ],
            ),
        )
    calipers.settle(None, full, exterior, report)
    for v in vertices:
        assert np.ndarray(3, "<i2", v.payload, 2, (32,)).tolist() == [512, -256, 0]
        assert np.ndarray(3, "<f2", v.payload, 26, (32,)).tolist() == [0.125, -0.0625, 0]
