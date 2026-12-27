"""Cockpit glass must read the same panel as the exterior, including its damage overlays (#1242)."""

import struct
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_damage import _plan
from tests.test_interior_glass import CRACK_UV, SHARD_UV, _host_window

from dsfforza.convert import forza2dsf, glass
from dsfforza.convert.forza2dsf import conversion
from dsfforza.formats import carbin

HOST = {"front": bytes((0, 5, 0, 1)), "rear": bytes((0, 22, 0, 1))}


def _pane(name, z):
    # Forza faces -z, DSF +z.
    points = [(-0.5, 0, -z), (0.5, 0, -z), (-0.5, 0.5, -z), (0.5, 0.5, -z)]
    verts = [carbin.Vertex(p, (0, 0), (0, 0), (0, 0, -z)) for p in points]
    sub = carbin.SubSection("window", 1, 4, (0, 1, 0, 1) * 2, [0, 1, 2, 2, 1, 3])
    return carbin.Section(name, (0, 0, 0), (0, 0, 0), (0, 0, 0), lod_vertices=verts, subsections=[sub])


def _donor(model, z):
    shard = ((0.48, 0.48, z), (0.46, 0.48, z), (0.48, 0.46, z))
    crack = ((0.1, 0.48, z), (0.1, 0.43, z), (0.105, 0.43, z))
    return _host_window((0, model), 1.0, 0.5, z, [(shard, SHARD_UV, (0.5,) * 3), (crack, CRACK_UV, (0.5,) * 3)])


def _damage(car, front, rear, rear_role=8):
    points = {(0, front): [(0, 0.25, 1)], (0, rear): [(0, 0.25, -1)]}
    plan = _plan(points, {(0, front): 8, (0, rear): rear_role, (0, 0): 38})
    plan._assign, plan._members, plan.report = {}, {}, {}
    plan._grids = {}
    plan.full_field.tris = [(((-1, 0, -0.5), (1, 0, -0.5), (0, 1, -0.5)), (0, rear), (0, 0, -1), False)]
    plan._host_cache = plan.independent = None
    plan.place = forza2dsf.Placement(0, 0)
    plan.car = car
    return plan


def _check_layers(opts, front, rear, rear_role=8):
    car = SimpleNamespace(body=[_pane("glassF", 1), _pane("glassR", -1)], scene=None)
    plan = _damage(car, front, rear, rear_role) if opts.damage else None
    skin, links = conversion._interior_glass_bindings(plan, car, opts, HOST)
    builder = forza2dsf.Builder(b"test", layout={glass.INTERIOR_GLASS: (28, 7)})
    subs = forza2dsf.add_geometry(
        builder,
        car.body,
        1,
        forza2dsf.Placement(0, 0),
        wheel=False,
        merge=True,
        shared={"glass": glass.INTERIOR_GLASS},
        skin=skin,
        glass_links=links,
        glass_rect=forza2dsf.INTERIOR_GLASS_RECT,
        host_glass=[_donor(5, 1), _donor(22, -1)],
    )
    # Read every indexed GLOBAL_Glass_LOD5 vertex (position, uv0, s9 in the 28-byte VDCL).
    layers = {front: set(), rear: set()}
    for sub in subs:
        assert sub.material == glass.INTERIOR_GLASS
        buf = builder.buffers[sub.stride]
        for start in range(sub.first_index, sub.first_index + sub.index_count, 3):
            uvs = []
            for i in builder.indices[start : start + 3]:
                z, u, v, model = struct.unpack_from("<h2x2exB", buf, (sub.base_vertex + i) * sub.stride + 4)
                assert model == (front if z > 0 else rear)
                uvs.append((u, v))
            layers[model].add(glass.interior_block(uvs))
    assert layers == {model: {"surface", "crack", "shard_bright"} for model in (front, rear)}


def test_host_free_uses_generated_role_8_models():
    opts = conversion.ConvertOptions(damage=True, host_free_hierarchy=True, glass_links=True)
    _check_layers(opts, 3, 18)
    _check_layers(opts, 4, 19)


def test_legacy_uses_donor_panels_including_hatch_without_rear_glass_record():
    opts = conversion.ConvertOptions(damage=True, glass_links=True)
    _check_layers(opts, 6, 23)
    _check_layers(opts, 6, 17, rear_role=124)


def test_legacy_without_damage_keeps_host_redirects():
    _check_layers(conversion.ConvertOptions(glass_links=True), 5, 22)


def test_host_free_never_reads_template_links_even_for_shadows():
    with patch.object(conversion, "host_glass_links", return_value=HOST) as read:
        for damage in (False, True):
            opts = conversion.ConvertOptions(host_free_hierarchy=True, damage=damage, glass_links=True)
            assert conversion._read_host_glass_links(None, None, opts) is None
        read.assert_not_called()
        assert conversion._read_host_glass_links(None, None, conversion.ConvertOptions(glass_links=True)) == HOST
        read.assert_called_once_with(None, None)


def test_host_free_without_damage_ignores_supplied_template_links():
    opts = conversion.ConvertOptions(host_free_hierarchy=True, damage=False, glass_links=True)
    assert conversion._interior_glass_bindings(None, None, opts, HOST) == ({}, None)


def test_missing_pane_without_a_positive_body_lod():
    car = SimpleNamespace(body=[SimpleNamespace(name="glassF", subsections=[])], scene=None)
    plan = SimpleNamespace(assignment=lambda _body, _lod: {})
    opts = conversion.ConvertOptions(damage=True, glass_links=True)
    assert conversion._interior_glass_bindings(plan, car, opts, HOST) == ({}, None)


def test_cockpit_and_shell_keep_glass_missing_from_full_lods():
    # The cockpit still draws the windscreen, and its shell the hatch glass.
    car = SimpleNamespace(body=[_pane("lexanF", 1), _pane("glassR", -1)], scene=None)
    plan = _damage(car, 3, 18, rear_role=124)
    opts = conversion.ConvertOptions(damage=True, glass_links=True, lods={4: 3, 8: 4, 16: 5})
    skin, links = conversion._interior_glass_bindings(plan, car, opts, HOST)
    assert links is None
    assert skin["glassF"] == skin["lexanF"] == bytes((0, 3, 0, 1))
    assert skin["glassR"] == bytes((0, 18, 0, 1))


def test_door_redirects_survive_alongside_paired_fh4_glass():
    car = SimpleNamespace(body=[_pane("glassF_fh4", 1)], scene=SimpleNamespace(door_panes={"glassLF"}))
    plan = _damage(car, 3, 18)
    door = SimpleNamespace(pair=(9, 10), role=31, part=19, record=SimpleNamespace(hinge=0))
    plan.panels[door.pair] = door
    plan.swinging.add(door.pair)
    opts = conversion.ConvertOptions(damage=True, glass_links=True)
    skin, links = conversion._interior_glass_bindings(plan, car, opts, HOST)
    assert links == {"glassLF": bytes((9, 10, 0, 1))}
    assert skin == {**links, "glassF_fh4": bytes((0, 3, 0, 1))}
