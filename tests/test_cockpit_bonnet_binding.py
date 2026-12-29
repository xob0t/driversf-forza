"""DriverEye (kind 1) bonnet and co-moving accessory UPVH role-4 binding (#1303)."""

from __future__ import annotations

import struct
from types import SimpleNamespace

import numpy as np
from tests.test_damage import _plan

from dsfforza.convert import fh4_glass, forza2dsf, glass
from dsfforza.convert.cockpit import interior
from dsfforza.convert.fh4 import parts as fh4_parts
from dsfforza.convert.fh4.lids import LidSection, RootLidTracker
from dsfforza.convert.forza2dsf import conversion
from dsfforza.formats import carbin

BONNET_PAIR = (15, 17)
BONNET_S9 = bytes((15, 17, 0, 1))
TRUNK_PAIR = (18, 21)
WHEEL_S9 = bytes((1, 1, 0, 1))
WINDSCREEN_S9 = bytes((0, 5, 0, 1))
CHASSIS_S9 = bytes((0, 0, 0, 1))


def _quad(z: float, *, y: float = 0.8) -> tuple[list[carbin.Vertex], list[int]]:
    pts = [(-0.4, y, z), (0.4, y, z), (-0.4, y + 0.1, z - 0.5), (0.4, y + 0.1, z - 0.5)]
    verts = [carbin.Vertex(p, (0.25, 0.25), (0.25, 0.25), (0.0, 1.0, 0.0)) for p in pts]
    return verts, [0, 1, 2, 2, 1, 3]


def _sub(material: str, lod: int = 0, indices: list[int] | None = None, *, lid_bind=None, origin=None):
    idx = [0, 1, 2, 2, 1, 3] if indices is None else indices
    args = (material, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, idx)
    if origin is not None:
        return fh4_glass.DoorSection(*args, origin)
    if lid_bind is not None:
        return LidSection(*args, lid_bind, None)
    return carbin.SubSection(*args)


def _sec(name: str, subs: list, *, lod: int = 0, z: float = -1.5) -> carbin.Section:
    verts, _ = _quad(z)
    if lod == 0:
        return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod0_vertices=verts, subsections=subs)
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=subs)


def _damage_plan(roles_by_pair: dict[tuple[int, int], int]):
    points = {pair: [(0.0, 0.5, 1.0)] for pair in roles_by_pair}
    plan = _plan(points, roles_by_pair)
    plan.independent = None
    return plan


def test_interior_bonnet_binding_requires_actual_role4_panel():
    # No damage plan -> no binding.
    car = SimpleNamespace(body=[], scene=None)
    assert conversion._interior_bonnet_binding(None, car) == (None, frozenset())

    # Only role 37 (front structure) and role 38 (chassis): never fall back to role 37.
    no_bonnet = _damage_plan({(0, 0): 38, (0, 3): 37})
    assert conversion._interior_bonnet_binding(no_bonnet, car) == (None, frozenset())

    # Xbox car (scene=None) with role 4: binds hood* sections, no FH4 lid_owners.
    with_bonnet = _damage_plan({(0, 0): 38, (0, 3): 37, BONNET_PAIR: 4})
    assert conversion._interior_bonnet_binding(with_bonnet, car) == (BONNET_S9, frozenset())


def test_interior_bonnet_binding_fh4_unique_hood_owners_and_swapped_bones():
    with_bonnet = _damage_plan({(0, 0): 38, BONNET_PAIR: 4, TRUNK_PAIR: 5})
    t_hood = tuple(map(tuple, np.eye(4)))
    t_trunk = tuple(
        map(tuple, np.diag([1.0, 1.0, 1.0, 1.0]) + np.array([[0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 2.0, 0]]))
    )
    t_shared = tuple(map(tuple, np.eye(4) * 2.0))

    # Swapped bone names (LAM_LP6704SV_10): hooda on boneTrunk, trunk on boneHood.
    # Also include an ambiguous bone shared by both hooda and trunk (must be excluded).
    hood_sec = _sec(
        "hooda",
        [
            _sub("body_fh4", 1, lid_bind=("hood", "bonetrunk", t_hood)),
            _sub("body_fh4", 1, lid_bind=("hood", "boneshared", t_shared)),
        ],
        lod=1,
    )
    trunk_sec = _sec(
        "trunk",
        [
            _sub("body_fh4", 1, lid_bind=("trunk", "bonehood", t_trunk)),
            _sub("body_fh4", 1, lid_bind=("trunk", "boneshared", t_shared)),
        ],
        lod=1,
    )
    car = SimpleNamespace(body=[hood_sec, trunk_sec], scene=SimpleNamespace())
    s9, owners = conversion._interior_bonnet_binding(with_bonnet, car)
    assert s9 == BONNET_S9
    assert owners == frozenset({("bonetrunk", t_hood)})


def test_split_bonnet_sections_separates_mixed_body_and_light_cover():
    t_hood = tuple(map(tuple, np.eye(4)))
    t_trunk = tuple(map(tuple, np.eye(4) * 2.0))
    owners = frozenset({("bonehood", t_hood), ("root", ("hood",))})

    hood = _sec("hooda", [_sub("body_fh4", 0)])
    xbox_vent = _sec("hooda_vent", [_sub("body", 0)])
    tach_glass = _sec("glass_glasstachcluster_fh4", [_sub("glass", 0, lid_bind=("hood", "bonehood", t_hood))])
    dash_glass = _sec("glass_glassgaugecluster_fh4", [_sub("glass", 0)])
    body_bonnet_tach = _sub("dsf_trim_art", 0, lid_bind=("hood", "bonehood", t_hood))
    body_root_vent = _sub("dsf_trim_art", 0, lid_bind=("hood", "root", ("hood",)))
    body_chassis = _sub("body_fh4", 0)
    body_trunk = _sub("dsf_trim_art", 0, lid_bind=("trunk", "bonetrunk", t_trunk))
    body_door = _sub("body_fh4", 0, origin=SimpleNamespace(bone="boneDoorLF"))
    mixed_body = _sec("body", [body_bonnet_tach, body_root_vent, body_chassis, body_trunk, body_door])

    lc_bonnet = _sub("glass", 0, lid_bind=("hood", "bonehood", t_hood))
    lc_fender = _sub("glass", 0)
    mixed_lc = _sec("light_cover", [lc_bonnet, lc_fender])

    reg, bon, copied = interior._split_bonnet_sections(
        [hood, xbox_vent, tach_glass, dash_glass, mixed_body, mixed_lc], 0, owners
    )
    assert [s.name for s in bon] == ["hooda", "hooda_vent", "glass_glasstachcluster_fh4", "body", "light_cover"]
    assert [s.name for s in reg] == ["glass_glassgaugecluster_fh4", "body", "light_cover"]
    bon_body = next(s for s in bon if s.name == "body")
    reg_body = next(s for s in reg if s.name == "body")
    assert bon_body.subsections == [body_bonnet_tach, body_root_vent]
    assert reg_body.subsections == [body_chassis, body_trunk, body_door]
    bon_lc = next(s for s in bon if s.name == "light_cover")
    reg_lc = next(s for s in reg if s.name == "light_cover")
    assert bon_lc.subsections == [lc_bonnet]
    assert reg_lc.subsections == [lc_fender]
    assert copied[id(bon_body)] == id(mixed_body)
    assert copied[id(reg_body)] == id(mixed_body)
    assert copied[id(bon_lc)] == id(mixed_lc)
    assert copied[id(reg_lc)] == id(mixed_lc)


def test_add_cockpit_geometry_writes_role4_s9_only_on_bonnet_and_accessories():
    t_hood = tuple(map(tuple, np.eye(4)))
    owners = frozenset({("bonehood", t_hood)})
    paint_uid = forza2dsf.PAINT
    glass_uid = glass.INTERIOR_GLASS
    trim_uid = bytes.fromhex("1122334455667788")

    # Minimal binding stub matching CockpitBinding's add_geometry contract.
    class _Binding:
        paint_uv = (0.1, 0.1)

        def __init__(self, shell_ids):
            self.shell_ids = set(shell_ids)
            self.decals = {}

        def material(self, _section, sub, shared):
            if sub.material == "body":
                return shared["paint"]
            if sub.material in ("glass", "frontwindow"):
                return shared["glass"]
            return trim_uid

        def sub_uv_batch(self, _section, _sub, _k_arr, _raw_uv0):
            return None, (0.25, 0.25), None, (None,)

        def triangle_uvs(self, _section, _sub, _k, raw):
            return [(0.25, 0.25)] * len(raw), None

    hood = _sec("hooda", [_sub("body", 0)], z=-1.6)
    tach_body = _sub("trim", 0, lid_bind=("hood", "bonehood", t_hood))
    chassis_body = _sub("body", 0)
    mixed_body = _sec("body", [tach_body, chassis_body], z=-1.1)
    tach_cover = _sec("glass_glasstachcluster_fh4", [_sub("glass", 0, lid_bind=("hood", "bonehood", t_hood))], z=-1.2)
    windscreen = _sec("glassF", [_sub("frontwindow", 0)], z=-0.6)
    wheel = _sec("steering_wheel", [_sub("trim", 0)], z=-0.2)
    dash = _sec("interior", [_sub("trim", 0)], z=-0.5)

    sections = [hood, mixed_body, tach_cover, windscreen, wheel, dash]
    builder = forza2dsf.Builder(
        b"test",
        layout={paint_uid: (32, 5), glass_uid: (28, 7), trim_uid: (28, 5)},
    )
    binding = _Binding(shell_ids=set())
    shared = {"paint": paint_uid, "glass": glass_uid, "trim": trim_uid}
    base_skin = {"glassF": WINDSCREEN_S9, "steering_wheel": WHEEL_S9}
    subs = interior._add_cockpit_geometry(
        builder,
        sections,
        0,
        forza2dsf.Placement(0.0, 0.0),
        binding,
        shared,
        base_skin,
        None,
        None,
        {},
        BONNET_S9,
        owners,
    )

    # Read (material, s9[:2]) per triangle across all emitted submodels.
    tri_s9: dict[tuple[bytes, tuple[int, int]], int] = {}
    for sub in subs:
        buf = builder.buffers[sub.stride]
        s9_off = 16 if sub.stride == 32 else 12
        for start in range(sub.first_index, sub.first_index + sub.index_count, 3):
            pairs = set()
            for i in builder.indices[start : start + 3]:
                b0, b1 = struct.unpack_from("<2B", buf, (sub.base_vertex + i) * sub.stride + s9_off)
                pairs.add((b0, b1))
            assert len(pairs) == 1
            key = (sub.material, pairs.pop())
            tri_s9[key] = tri_s9.get(key, 0) + 1

    # Bonnet paint (hooda, 2 tris), bonnet tach trim (body LidSection, 2 tris), and
    # bonnet tach glass cover (glass_glasstachcluster_fh4, 2 tris) all get (15, 17).
    assert tri_s9[(paint_uid, BONNET_PAIR)] == 2
    assert tri_s9[(trim_uid, BONNET_PAIR)] == 2
    assert tri_s9[(glass_uid, BONNET_PAIR)] == 2
    # Stationary body paint (2 tris) and dash trim (2 tris) stay on chassis (0, 0).
    assert tri_s9[(paint_uid, (0, 0))] == 2
    assert tri_s9[(trim_uid, (0, 0))] == 2
    # Steering wheel stays on (1, 1); windscreen stays on (0, 5) (frame cut splits the quad).
    assert tri_s9[(trim_uid, (1, 1))] == 2
    assert tri_s9[(glass_uid, (0, 5))] > 0
    assert (glass_uid, (0, 0)) not in tri_s9


def test_driver_meshes_sync_root_lids_mirrors_voronoi_promotions():
    sections: dict[str, carbin.Section] = {}
    cabin: dict[str, carbin.Section] = {}
    tracker = RootLidTracker()
    driver_meshes = fh4_parts._DriverMeshes(cabin)

    def _model(name: str):
        bone = SimpleNamespace(name="root", transform=np.eye(4))
        model = SimpleNamespace(skeleton=SimpleNamespace(bones=[bone]))
        mesh = SimpleNamespace(bone_index=0, skinning_elements_count=0, name=name)
        return model, mesh

    def _pts(x0, x1, y, z0, z1):
        pts = [(x0, y, z0), (x0, y, z1), (x1, y, z1), (x1, y, z0)]
        verts = [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (0.0, 1.0, 0.0)) for p in pts]
        return verts, np.array([0, 1, 2, 0, 2, 3])

    # Bonnet skin at z in [-2, -1], chassis at z in [-1, 1].
    hv, hi = _pts(-0.6, 0.6, 0.0, -2.0, -1.0)
    bv, bi = _pts(-0.6, 0.6, 0.0, -1.0, 1.0)
    # Accessory on the bonnet (passes Voronoi) vs accessory far on the roof (fails Voronoi).
    on_v, on_i = _pts(-0.1, 0.1, 0.01, -1.6, -1.4)
    off_v, off_i = _pts(-0.1, 0.1, 0.01, 0.4, 0.6)

    hm, hmesh = _model("hood_a_LODS0")
    fh4_parts.add(sections, "hooda", 1, "body_fh4", hv, hi)
    tracker.record("Hood", "hooda", "body_fh4", hm, hmesh, "hood", None, sections["hooda"].subsections[-1:])
    driver_meshes.add("hooda", "body_fh4", hm, hmesh, hv, hi, root_ext=("hooda", 0))

    fh4_parts.add(sections, "body", 1, "body_fh4", bv, bi)

    om, omesh = _model("hoodVent_a_LODS0")
    fh4_parts.add(sections, "body", 1, "dsf_trim_art", on_v, on_i)
    ext_on = len(sections["body"].subsections) - 1
    tracker.record("Hood", "body", "dsf_trim_art", om, omesh, "hoodvent", None, sections["body"].subsections[-1:])
    driver_meshes.add("body", "dsf_trim_art", om, omesh, on_v, on_i, root_ext=("body", ext_on))

    fm, fmesh = _model("hoodTrim_a_LODS0")
    fh4_parts.add(sections, "body", 1, "dsf_trim_art", off_v, off_i)
    ext_off = len(sections["body"].subsections) - 1
    tracker.record("Hood", "body", "dsf_trim_art", fm, fmesh, "hoodtrim", None, sections["body"].subsections[-1:])
    driver_meshes.add("body", "dsf_trim_art", fm, fmesh, off_v, off_i, root_ext=("body", ext_off))

    tracker.bind(sections)
    driver_meshes.sync_root_lids(sections)

    assert isinstance(cabin["hooda"].subsections[0], LidSection)
    assert cabin["hooda"].subsections[0].lid_bind == ("hood", "root", ("hood",))
    # Bonnet vent promoted; stationary trim over the roof stays plain SubSection.
    assert isinstance(cabin["body"].subsections[0], LidSection)
    assert cabin["body"].subsections[0].lid_bind == ("hood", "root", ("hood",))
    assert type(cabin["body"].subsections[1]) is carbin.SubSection
