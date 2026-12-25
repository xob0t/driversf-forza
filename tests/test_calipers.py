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


def _host_with_panel_models(extra_parts: list[tuple[int, int, int]], *, leading_parts: list[tuple[int, int, int]] = ()):
    """Build a synthetic 4-wheel host with existing front knuckles (155, 156), bare rear
    wheels (29, 30), and extra type-1 records specified as (model, slot, vmask)."""
    from tests.test_rear_wheel_part import _modl

    full, ext = _host()
    for vehc in (full, ext):
        _with_drsp(vehc)
    u_node = chnk.child(chnk.child(full, "NONR"), "UPVH")
    m_node = chnk.child(chnk.child(full, "NONR"), "MODL")
    base = upvh.parse(u_node.payload)
    part_uids = upvh.modl_part_uids(m_node.payload)
    lf_uid = bytes((0x51, 0x12, 0, 0, 0, 0, 0x28, 0x2D))
    rf_uid = bytes((0x52, 0x12, 0, 0, 0, 0, 0x28, 0x2D))
    part_entries = [(u, [(4, [])]) for u in part_uids] + [(lf_uid, [(4, [])]), (rf_uid, [(4, [])])]
    m_node.payload = _modl(part_entries)

    def make_part(uid: bytes, role: int, model: int, slot: int, vmask: int, *, hinge: int = -1, subtree: int = 1):
        rec = bytearray(upvh.RECORD_SIZE)
        rec[:8] = upvh.swap_uid(uid)
        struct.pack_into("<HHH", rec, 8, 1, role, 0)
        struct.pack_into("<H", rec, 0x14, subtree)
        rec[0x1A:0x44] = b"\xff" * (0x44 - 0x1A)
        struct.pack_into("<h", rec, 0x1C, hinge)
        struct.pack_into("<h", rec, 0x2A, model)
        struct.pack_into("<H", rec, 0x32, vmask)
        struct.pack_into("<h", rec, 0x34, slot)
        return bytes(rec)

    wheel_recs = []
    for i, role in enumerate((28, 27, 30, 29)):
        rec = bytearray(base.records[i].raw)
        struct.pack_into("<H", rec, 10, role)
        wheel_recs.append(bytes(rec))

    records = [
        make_part(rf_uid, 156, 1, 1, 0xFFFF, hinge=0, subtree=2),
        wheel_recs[0],
        make_part(lf_uid, 155, 2, 2, 0xFFFF, hinge=1, subtree=2),
        wheel_recs[1],
        *(make_part(part_uids[0], 35, model, slot, vmask) for model, slot, vmask in leading_parts),
        wheel_recs[2],
        wheel_recs[3],
        *(make_part(part_uids[0], 36, model, slot, vmask) for model, slot, vmask in extra_parts),
    ]
    hinges = hubs._hinge(base.table("wheels"), 0) + hubs._hinge(base.table("wheels"), 1)
    head = bytearray(base.data[: upvh.HEADER_SIZE])
    struct.pack_into("<I", head, 16, len(records))
    head[0x2A] = 2
    tail = base.data[base.offsets["bodies"] :]
    u_node.payload = bytes(head) + b"".join(records) + hinges + tail
    return full, ext, u_node


def test_hub_install_respects_32bit_visible_model_limit():
    """Visible (vmask != 0) type-1 records must stay < 32 so 0088CD89's 32-bit
    variant_initial_mask shift never wraps or culls panels (issue #1052)."""
    # 1. Host like 175/203/302/303: max visible model = 30; adding 2 rear hubs pushes it to 32 -> rejected.
    full, ext, u_node = _host_with_panel_models([(30, 20, 0xFFFF)])
    before = u_node.payload
    assert hubs.install(None, full, ext, None, ("LF", "RF", "LR", "RR"), b"test") == {}
    assert u_node.payload == before

    # 2. Same host requesting only existing front corners (len(missing) == 0) stays at 30 < 32 -> accepted.
    res_front = hubs.install(None, full, ext, None, ("LF", "RF"), b"test")
    assert set(res_front) == {"LF", "RF"}

    # 3. Same host requesting 1 rear corner (len(missing) == 1) reaches 31 < 32 -> accepted.
    full1, ext1, u_node1 = _host_with_panel_models([(30, 20, 0xFFFF)])
    res_one = hubs.install(None, full1, ext1, None, ("LR",), b"test")
    assert set(res_one) == {"LR"}
    h1 = upvh.parse(u_node1.payload)
    assert max(r.model for r in h1.records if r.type == 1 and upvh.read_variant_mask(r.raw) != 0) == 31

    # 4. Trailing hidden (vmask == 0) record at model 32 alongside visible model 29 -> 2 rear hubs fit (vis 31, hid 34).
    full_hid, ext_hid, u_node_hid = _host_with_panel_models([(29, 20, 0xFFFF), (32, 21, 0x0000)])
    res_hid = hubs.install(None, full_hid, ext_hid, None, ("LR", "RR"), b"test")
    assert set(res_hid) == {"LR", "RR"}
    h_hid = upvh.parse(u_node_hid.payload)
    assert max(r.model for r in h_hid.records if r.type == 1 and upvh.read_variant_mask(r.raw) != 0) == 31
    assert max(r.model for r in h_hid.records if r.type == 1 and upvh.read_variant_mask(r.raw) == 0) == 34

    # 5. Leading hidden (vmask == 0) record at model 32 before missing rear wheels would push the new
    # visible rear knuckle itself past 31 -> rejected without mutating the host.
    full_lead, ext_lead, u_node_lead = _host_with_panel_models([(29, 20, 0xFFFF)], leading_parts=[(32, 21, 0x0000)])
    before_lead = u_node_lead.payload
    assert hubs.install(None, full_lead, ext_lead, None, ("LR", "RR"), b"test") == {}
    assert u_node_lead.payload == before_lead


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
    # Front-facing plane above the upright (wide enough to cover grazing hemisphere rays).
    # The stationary arch blocks the same rays on every turn, even when the wheel blocks them too.
    empty = np.empty((0, 3, 3))
    roof = np.array([[[-100, 1, -100], [100, 1, -100], [0, 1, 100]]], float)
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
        mock.patch.object(calipers, "_pack_clamped", return_value=b"packed") as pack,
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
    # After full rotors crowd out the cabin on the no-caliper baseline, stepping to
    # plain rotors re-enables calipers and keeps them alongside the plain rotors.
    assert calls == [
        (False, True, True),
        (False, False, True),
        (False, True, "plain"),
        (False, False, "plain"),
    ]
    assert restored == 2 and report["brake_calipers"] == {"LF": {}}
    assert report["brake_rotors"]["mode"] == "plain"
    assert report["chase_cabin"]["cabin"] == "chase ring"


def test_retry_ladder_reenables_calipers_across_ordinary_steps():
    """Stepping down interior, rotors or LODs re-enables calipers; dropping rotors keeps them off."""
    car = SimpleNamespace(
        name="TEST",
        body=[SimpleNamespace(subsections=[SimpleNamespace(lod=3), SimpleNamespace(lod=4), SimpleNamespace(lod=1)])],
    )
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
        probe_attempts=1,
    )

    def run_scenario(fail_fn):
        calls = []

        def convert(_stream, full, _exterior, _car, _dims, opts, **kwargs):
            interior = kwargs["interior"]
            calls.append((opts.cockpit, opts.brake_rotors, opts.lods[4], opts.brake_calipers))
            over_kinds = fail_fn(opts)
            full["over"] = 0 in over_kinds
            interior["over"] = 1 in over_kinds
            _exterior["over"] = 2 in over_kinds
            report = {"chase_cabin": {"cabin": "whole cockpit cabin"}, "brake_rotors": bool(opts.brake_rotors)}
            if opts.brake_rotors is True:
                report["brake_rotors_simplifiable"] = True
            if opts.brake_calipers and opts.brake_rotors:
                report["brake_calipers"] = {"LF": {}}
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
            mock.patch.object(port_car, "child", return_value=None),
            mock.patch.object(port_car.spool_limits, "compact_materials"),
            mock.patch.object(calipers, "settle"),
        ):
            _, report = port_car.build_car(None, [], 1, 2, car, None, args, {}, {1: 1}, lambda _: None)
        return calls, report

    # 1. Converted cockpit overflows -> drops to host interior -> re-enables calipers and keeps them.
    calls, report = run_scenario(lambda o: {1} if o.cockpit else set())
    assert calls == [(True, True, 3, True), (True, True, 3, False), (False, True, 3, True)]
    assert report["brake_calipers"] == {"LF": {}}

    # 2. Full rotors overflow -> simplifies to plain rotors -> re-enables calipers and keeps them.
    calls, report = run_scenario(lambda o: {0} if o.brake_rotors is True else set())
    assert calls == [(True, True, 3, True), (True, True, 3, False), (True, "plain", 3, True)]
    assert report["brake_calipers"] == {"LF": {}}

    # 3. Full + plain rotors overflow -> drops rotors -> calipers stay off even after LOD step.
    calls, report = run_scenario(lambda o: {0} if (o.brake_rotors or o.lods[4] == 3) else set())
    assert calls == [
        (True, True, 3, True),
        (True, True, 3, False),
        (True, "plain", 3, True),
        (True, "plain", 3, False),
        (True, False, 3, False),
        (True, False, 4, False),
    ]
    assert "brake_calipers" not in report


def test_clip_clamp_uv_and_add_parts():
    # One triangle wholly inside, one wholly outside (v < 0), one straddling u = 0.
    tris = np.array([[0, 1, 2], [0, 1, 2], [0, 1, 2]], dtype=np.int32)
    uv = np.array(
        [
            [[0.2, 0.2], [0.4, 0.2], [0.2, 0.4]],
            [[0.3, -0.8], [0.5, -0.8], [0.3, -0.6]],
            [[-0.25, 0.25], [0.75, 0.25], [0.75, 0.75]],
        ],
        dtype=np.float64,
    )
    clamped, clip = calipers._clip_clamp_uv(tris, uv)
    assert clip is not None
    assert (clamped >= 0.0).all() and (clamped <= 1.0).all()
    # In-bounds triangle untouched; wholly outside triangle clamped to v=0 without splitting.
    np.testing.assert_allclose(clamped[0], uv[0])
    np.testing.assert_allclose(clamped[1], [[0.3, 0.0], [0.5, 0.0], [0.3, 0.0]])
    # Straddling triangle split along u=0 into inside (>=0) + outside (clamped to u=0): 3 tris total -> 5 total.
    assert len(clamped) == 5
    # Barycentric weights sum to 1 and lie in [0, 1].
    np.testing.assert_allclose(clip.bary.sum(axis=2), 1.0)
    assert (clip.bary >= -1e-12).all() and (clip.bary <= 1.0 + 1e-12).all()
    # Inside sub-triangles preserve the exact interior UV gradient (u=0..0.75); outside piece clamps u=0.
    split_u = clamped[2:, :, 0]
    assert any(np.allclose(row, 0.0) for row in split_u)
    assert any(np.isclose(row.max(), 0.75) and np.isclose(row.min(), 0.0) for row in split_u)

    # Wholly outside submesh clamps without needing a ClippedMesh.
    clamped_only, clip_none = calipers._clip_clamp_uv(tris[1:2], uv[1:2])
    assert clip_none is None
    np.testing.assert_allclose(clamped_only, [[[0.3, 0.0], [0.5, 0.0], [0.3, 0.0]]])

    # Clipped add_parts interpolates positions, normals and sky via barycentric weights.
    s = _section()
    s.subsections[0].indices = [0, 1, 2]
    s.subsections[0].uv_transform = (-0.5, 1.0, 0.0, 1.0) * 2  # u in [-0.5, 0.5], straddles u=0
    mount = hubs.Hub(1, 7, 8, 20, 6)
    brakes = calipers.Brakes({"LF": s}, {"LF": mount}, {"LF": (0.0, 0.0, 0.0)}, 0.0, None)
    art = decals.Plan()
    with (
        mock.patch.object(calipers.fm, "texture_path", return_value=Path("nodamage_LOD0.xds")),
        mock.patch.object(calipers.fm, "AtlasCache") as atlas,
        mock.patch.object(calipers.fm, "shader_settings", return_value={}),
        mock.patch.object(calipers, "_pack_clamped", return_value=b"packed"),
    ):
        atlas.return_value.get.return_value = (4, 4, bytes(64))
        calipers.plan(art, Path(), brakes)
    assert id(s.subsections[0]) in brakes.clips
    brakes.skies[id(s.lod0_vertices)] = np.array([0.0, 1.0, 0.5, 0.0])
    uid = b"material"
    binding = SimpleNamespace(decals=art.routes, installed=SimpleNamespace(materials={decals.PREFIX + "caliper": uid}))
    builder = Builder(b"test", layout={uid: (32, 5)})
    lods = {0: {4: []}}
    calipers.add_parts(builder, lods, 4, binding, brakes, exterior=False)
    assert len(builder.indices) == len(brakes.clips[id(s.subsections[0])].tri_indices) * 3
    # The midpoint cut vertex at u=0 lies halfway between v0=(0,0,0) and v1=(1,0,0) -> x=-0.5 in DSF, sky=0.5.
    data = builder.buffers[32]
    nverts = len(data) // 32
    xyz = np.ndarray((nverts, 3), "<i2", data, 0, (32, 2)) / 4096
    sky = np.ndarray(nverts, "<i2", data, 6, (32,)) / 4096
    cut_mask = np.isclose(xyz[:, 0], -0.5, atol=1e-3) & np.isclose(xyz[:, 1], 0.0, atol=1e-3)
    assert cut_mask.any() and np.allclose(sky[cut_mask], 0.5, atol=1e-3)


def test_pack_clamped_replicates_edge_not_wrap():
    # 64x64 image: left column (x=0) is bright red (255,0,0,200), right column (x=63) is bright blue (0,0,255,40).
    # A triangle touching x=0 gets a 4-texel guard border x=-4..-1: CLAMP_TO_EDGE must fill it red (alpha 200),
    # NOT wrap blue (alpha 40) from x=60..63!
    h, w = 64, 64
    img = np.zeros((h, w, 4), dtype=np.uint8)
    img[:, :4] = (255, 0, 0, 200)
    img[:, -4:] = (0, 0, 255, 40)
    uv = np.array([[[0.0, 0.0], [0.06, 0.0], [0.0, 0.06]]], dtype=np.float64)
    route = decals.Route("caliper", uv.copy(), np.ones(1, dtype=bool))
    src_dxt5 = dds.encode_dxt5(img.tobytes(), w, h)
    with mock.patch.object(decals, "_untiled", return_value=(src_dxt5, w, h, b"DXT5")):
        blob = calipers._pack_clamped(Path("dummy.xds"), img, [route])
    ph, pw = struct.unpack_from("<II", blob, 12)
    assert pw < w and ph < h
    # Decode mip-0 DXT5 blocks and verify the top-left guard block (u=0..3, v=0..3, source x=-4..-1, y=-4..-1)
    # is clamped red with alpha ~200, not wrapped blue with alpha ~40.
    a0, a1 = blob[128], blob[129]
    c0, _ = struct.unpack_from("<HH", blob, 128 + 8)
    assert a0 >= 190 and a1 >= 190
    r0, b0 = (c0 >> 11) & 31, c0 & 31
    assert r0 >= 28 and b0 <= 2
    # Full-sheet fallback insets boundary UVs to [0.5/w, 1-0.5/w].
    full_uv = np.array([[[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]]], dtype=np.float64)
    full_route = decals.Route("caliper", full_uv.copy(), np.ones(1, dtype=bool))
    with mock.patch.object(decals, "_untiled", return_value=(src_dxt5, w, h, b"DXT5")):
        calipers._pack_clamped(Path("dummy.xds"), img, [full_route])
    assert full_route.uv.min() >= 0.5 / w - 1e-12
    assert full_route.uv.max() <= 1.0 - 0.5 / w + 1e-12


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
        mock.patch.object(calipers, "_pack_clamped", return_value=b"packed"),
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

    # Also verify syncing an under-shrunk non-caliper family down to baseline + resetting caliper_blob,
    # and fit_texture spending only caliper mips (reverting cleanly if still over).
    aux = b"B" * 8
    old2 = full(texture(art, large), texture(aux, tiny))
    art2, aux2, cal2 = texture(art, tiny), texture(aux, large), texture(part, tiny)
    new2 = full(art2, aux2, cal2)
    before2 = {
        "decals": {
            "uids": {"nodamage": art.hex(), "undercarriage.xds": aux.hex()},
            "bytes": {"nodamage": len(large), "undercarriage.xds": len(tiny)},
            "mips_skipped": {"undercarriage.xds": 2},
        }
    }
    after2 = {
        "decals": {
            "uids": {"nodamage": art.hex(), "undercarriage.xds": aux.hex(), calipers.FAMILY: part.hex()},
            "bytes": {"nodamage": len(tiny), "undercarriage.xds": len(large), calipers.FAMILY: len(tiny)},
            "mips_skipped": {"nodamage": 1, "undercarriage.xds": 1, calipers.FAMILY: 2},
        }
    }
    # With aux synced down to tiny, full-res `large` caliper fits with 0 mips skipped!
    calipers.restore_artwork(new2, after2, old2, before2, lambda _: [], lambda _: None, caliper_blob=large)
    assert chnk.child(art2, "DXTC").payload == large
    assert chnk.child(aux2, "DXTC").payload == tiny
    assert chnk.child(cal2, "DXTC").payload == large
    assert after2["decals"]["mips_skipped"] == {"undercarriage.xds": 2}
    # fit_texture: reverts cleanly when shrinking caliper alone cannot fix overflow.
    assert not calipers.fit_texture(new2, after2["decals"], lambda _: ["VEHC read size exceeded"], lambda _: None)
    assert chnk.child(cal2, "DXTC").payload == large
    # fit_texture: succeeds when shrinking caliper alone fixes overflow.
    assert calipers.fit_texture(
        new2,
        after2["decals"],
        lambda _: ["VEHC read size exceeded"] if chnk.child(cal2, "DXTC").payload == large else [],
        lambda _: None,
    )
    assert chnk.child(cal2, "DXTC").payload != large
    assert after2["decals"]["mips_skipped"][calipers.FAMILY] >= 1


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
