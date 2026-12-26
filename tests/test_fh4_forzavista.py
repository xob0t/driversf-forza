"""FH4 opening-panel detail must never enter the driving views."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import fh4, fh4_emblems, fh4_paint, forza2dsf
from dsfforza.convert import fh4_forzavista as vista
from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.mesh_fields import DECAL_CLEAN_UV1
from dsfforza.convert.damage.plan import DamagePlan
from dsfforza.convert.dsf_common import PAINT, Placement
from dsfforza.convert.dsf_materials import PAINT_TEXEL_UV
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.convert.forza2dsf.car import ForzaCar, SceneInputs


def _model(name, *, bone="root", groups=5, mask=1, mesh_mask=1, render_pass=17, skin=0):
    mesh = SimpleNamespace(
        name=name + "_a_LODS",
        levels_of_detail=mesh_mask,
        render_pass=render_pass,
        skinning_elements_count=skin,
        material_id=0,
        bone_index=0,
    )
    model = SimpleNamespace(
        attachment=(0, rf"Game:\Media\cars\x\{name}_a.modelbin"),
        draw_groups=groups,
        skeleton=SimpleNamespace(bones=[SimpleNamespace(name=bone)]),
        meshes=[mesh],
    )
    return "Engine", model, mask, 0, False


def _draw(assembly, count=3):
    xyz = np.zeros((count, 3))
    xyz[:, 1] = 1
    return vista.Draw(assembly, xyz, xyz.copy(), np.arange(count), (20, 40, 60))


def _car(*draws):
    return ForzaCar("test", Path(), [], [], [], scene=SceneInputs([], {}, [], forzavista=list(draws)))


def test_stock_group_lod_pass_and_bone_are_independent():
    models = [
        _model("engine", groups=4),
        _model("enginebay", groups=2),
        _model("enginebay", mask=2),
        _model("trunkbay", mesh_mask=2),
        _model("trunkbay", render_pass=0x38),
        _model("trunkbay", skin=1),
        _model("hoodliner", bone="boneHoodStrutUpper"),
        _model("trunkliner", bone="root"),
        _model("doorjamb"),
        _model("engine"),
        _model("trunkbay", groups=47),
        _model("hoodliner", bone="boneHood"),
        _model("trunkliner", bone="boneTrunk"),
    ]
    assert sorted(a for a, _, _ in vista.candidates(models)) == ["engine", "hoodliner", "trunkbay", "trunkliner"]


def test_visible_engine_even_in_separate_attachment_excludes_engine_and_bay():
    models = [_model("engine"), _model("enginebay"), _model("engine", mask=126, mesh_mask=2), _model("trunkbay")]
    assert [a for a, _, _ in vista.candidates(models)] == ["trunkbay"]
    assert not list(vista.candidates([_model("engine", mask=3, mesh_mask=3)]))


def test_shared_bay_level_is_decoded_once_and_backing_is_skipped():
    shared = _model("enginebay", mask=3, mesh_mask=3)
    model = shared[1]
    model.materials = [SimpleNamespace(name="frame"), SimpleNamespace(name="BackfacingGeo|enginebay_a")]
    model.meshes.append(SimpleNamespace(**dict(vars(model.meshes[0]), material_id=1)))
    xyz = np.arange(12).reshape(4, 3)
    indices = np.array([3, 2, 0])
    draws = []
    with (
        patch.object(fh4, "decode", return_value=(xyz, -xyz, 0, indices)) as decode,
        patch.object(vista, "swatch", return_value=(40, 20, 10)),
    ):
        vista.collect(SimpleNamespace(ns={}), [shared], draws)
    decode.assert_called_once_with(model, model.meshes[0])
    assert len(draws) == 1
    draw = draws[0]
    assert len(draw.positions) == 3
    np.testing.assert_array_equal(draw.positions[draw.indices], xyz[indices])
    np.testing.assert_array_equal(draw.normals[draw.indices], -xyz[indices])


def test_rake_matches_body_space_without_translation_of_normals():
    item = _draw("engine")
    pivot = (0.3, -0.5)
    theta = 0.1
    fh4._apply_rake_pitch([], [], [item], {}, {}, *pivot, theta)
    cs = (np.cos(theta), np.sin(theta))
    np.testing.assert_allclose(item.positions[0], fh4._pitch_point((0, 1, 0), *pivot, *cs))
    np.testing.assert_allclose(item.normals[0], fh4._pitch_vector((0, 1, 0), *cs))


def test_collect_uses_resolved_binding_even_for_similarly_named_paint():
    part = _model("enginebay")
    model = part[1]
    keys = SimpleNamespace(
        UniqueBaseColorSwitchBool=1, CH1DiffuseTextureSwitchBool=2, ColorGroupSwitchBool=3, PaintColorColorParam=4
    )
    fields = {k: SimpleNamespace(value=False) for k in range(1, 4)}
    fields[4] = SimpleNamespace(value=(1.0, 0.0, 0.0, 1.0))
    names = ["ID01_carPaint", "ID21_carPaint", "carpaint|enginebay_a", "carpaint_interior", "hood", "mapped", "unbound"]
    model.materials = [
        SimpleNamespace(name=name, params=SimpleNamespace(shader_name="carpaint_standard", parameters=fields))
        for name in names
    ]
    model.materials[3].params.shader_name = "carpaint_standard_interior"
    model.materials[5].params.parameters = fields | {keys.CH1DiffuseTextureSwitchBool: SimpleNamespace(value=True)}
    model.meshes = [SimpleNamespace(**dict(vars(model.meshes[0]), material_id=i)) for i in range(len(names))]
    attachment = SimpleNamespace(path="bay", paint_flags=dict(zip(names[:-1], [1, 0, 1, 1, 4, 1], strict=True)))
    lib = SimpleNamespace(ns={"ShaderParameterName": keys}, read=Mock(), model=Mock(return_value=model))
    fh4_paint.apply(lib, attachment)
    draws = []
    xyz = np.eye(3)
    fixed = (140, 43, 14)
    with (
        patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))),
        patch.object(vista, "swatch", return_value=fixed),
    ):
        vista.collect(lib, [part], draws)
    assert [d.rgb for d in draws] == [None, fixed, None, fixed, None, fixed, fixed]


def _paint_plan(pair, *, host_free):
    plan = object.__new__(DamagePlan)
    plan.f2d = forza2dsf
    plan.car = _car()
    plan.place = Placement(0, 0)
    plan.panels = {pair: SimpleNamespace(part=1, role=38)}
    plan.chassis = pair
    plan.swinging = set()
    plan.independent = None
    plan._host_free_mesh = host_free
    plan._hf_panel_boxes = {}
    plan.forza_box = Box((-1, -1, -1), (1, 1, 1))
    plan._pin_near = {}
    plan._disp_array = lambda _field, _pair, pos, _codes: np.full_like(pos, 0.25)
    plan.report = {}
    # Three charts on a single triangle, two copies on the first corner's chart.
    charts = Mock(groups={}, tris=[])
    charts.lookup_group_arrays.side_effect = [
        (np.full((3, 2), 0.5), np.arange(3), np.ones(3, bool)),
        (np.full((2, 2), 0.75), np.zeros(2, int), np.ones(2, bool)),
    ]
    plan.full_field = SimpleNamespace(local=set(), uv1=None if host_free else charts)
    return plan


def test_paint_and_fixed_share_an_owner_but_only_paint_gets_uv1_and_seam_copies():
    pair = (2, 3)
    fixed = _draw("enginebay")
    live = replace(fixed, positions=np.eye(3), rgb=None)
    textures = SimpleNamespace(paint_uv=PAINT_TEXEL_UV, mul_to_refl={})
    for host_free in (False, True):
        plan = _paint_plan(pair, host_free=host_free)
        builder = Builder(b"test")
        private = b"material"
        builder.layout[private] = (28, 5)
        panels = {}
        detail = vista.Replacement({"enginebay": pair}, [live, fixed])
        with patch.object(vista, "_palette", return_value=(private, {fixed.rgb: (0.5, 0.5)}, 128)) as palette:
            detail.install(plan, builder, panels, textures)
        assert palette.call_args.args[-1] == [fixed]
        assert [(s.material, s.stride) for s in panels[pair]] == [(private, 28), (PAINT, 32)]
        assert plan.report["forzavista"]["parts"]["enginebay"]["paint_triangles"] == 1
        merged = plan._merge(builder, panels)
        assert vista.merged_count({0: {4: merged}}, textures) == 2
        assert builder.indices[:6] == builder.indices[6:]
        assert builder.indices[3:6] == ([0, 1, 2] if host_free else [0, 3, 4])
        buf = builder.buffers[32]
        assert len(buf) == (3 if host_free else 5) * 32
        for i in builder.indices[3:6]:
            offset = i * 32
            uv = np.frombuffer(buf, "<f2", 4, offset + 8)
            np.testing.assert_array_equal(uv[:2], np.float16(PAINT_TEXEL_UV))
            expected = DECAL_CLEAN_UV1 if host_free else (0.5 if i == 0 else 0.75)
            np.testing.assert_array_equal(uv[2:], np.float16(expected))
            assert tuple(buf[offset + 16 : offset + 18]) == pair
            pos = np.frombuffer(buf, "<i2", 3, offset) / 4096
            np.testing.assert_array_equal(np.frombuffer(buf, "<f2", 3, offset + 24), pos + 0.25)


def test_all_paint_needs_no_private_texture():
    pair = (0, 0)
    plan = _paint_plan(pair, host_free=True)
    live = replace(_draw("enginebay"), rgb=None)
    detail = vista.Replacement({"enginebay": pair}, [live])
    with patch.object(vista, "_palette") as palette:
        detail.install(plan, Builder(b"test"), {}, SimpleNamespace(paint_uv=PAINT_TEXEL_UV))
    palette.assert_not_called()
    assert plan.report["forzavista"]["texture_bytes"] == 0


def test_normal_incidence_swatches_use_linear_rgb_and_f0():
    assert vista.reflectance((0, 1, 0), (1, 0, 0)) == (255, 255, 0)
    assert vista.reflectance((0, 0, 0), (0.04,) * 3) == (56, 56, 56)
    material = SimpleNamespace(
        params=SimpleNamespace(
            shader_name="int_simplediffuse",
            parameters={
                1472405926: SimpleNamespace(value=(0, 1, 0.5, 1)),
                2475239088: SimpleNamespace(value=(0.08, 0.08, 1, 1)),
                fh4_emblems.COLOUR: SimpleNamespace(value=(0.5, 0.5, 0, 1)),
            },
        )
    )
    assert vista.swatch({}, material) == (56, 255, 188)
    material.params.shader_name = "ext_simplemetal"
    assert vista.swatch({}, material) == (56, 56, 0)


def test_full_mask_only_and_direct_owners():
    car = _car(*map(_draw, vista.BONES))
    pairs = {38: (0, 0), 4: (5, 6), 5: (7, 8)}
    plan = SimpleNamespace(
        car=car,
        chassis=(0, 0),
        panels={p: SimpleNamespace(part=i) for i, p in pairs.items()},
        _first=lambda roles: pairs.get(roles[0]),
    )
    for mask in (1, 2, 8, 16, 64):
        assert vista.replacement(plan, mask, object()) is None
    assert vista.replacement(plan, 4, None) is None
    picked = vista.replacement(plan, 4, object())
    assert picked.owners == {
        "engine": (0, 0),
        "enginebay": (0, 0),
        "trunkbay": (0, 0),
        "hoodliner": (5, 6),
        "trunkliner": (7, 8),
    }
    del pairs[5]
    assert "trunkliner" not in vista.replacement(plan, 4, object()).owners
    plan.car = replace(car, scene=None)
    assert vista.replacement(plan, 4, object()) is None


def test_split_exposed_keeps_source_but_leaves_unrelated_trim():
    source = vista.DrivingSection("frame", 3, 4, (0, 1, 0, 1) * 2, [0, 1, 2], "enginebay")
    marked = replace(source, indices=[3, 4, 5])
    other = replace(source, assembly="trunkbay")
    plan = vista.Replacement({"enginebay": (0, 0)}, [])
    tris = {id(marked): 1, id(other): 2}
    assert plan.separate([SimpleNamespace(subsections=[marked, other])], tris) == {id(marked): 1}
    assert tris == {id(other): 2}


def test_bundled_engine_bay_replaces_the_low_engine_surface():
    source = _model("engine")
    source[1].materials = [SimpleNamespace(name="frame|enginebay_a")]
    xyz = np.eye(3)
    draws = []
    with (
        patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))),
        patch.object(vista, "swatch", return_value=(40, 20, 10)),
    ):
        vista.collect(SimpleNamespace(ns={}), [source], draws)
    bay = SimpleNamespace(assembly="enginebay")
    sections = [SimpleNamespace(subsections=[bay])]
    owners = {"engine": (0, 0)}
    assert vista.Replacement(owners, draws).separate(sections, {id(bay): 1}) == {id(bay): 1}
    assert not vista.Replacement(owners, [_draw("engine")]).separate(sections, {id(bay): 1})


def test_panel_and_merged_body_both_replace_the_coarse_draw():
    builder = Builder(b"test")
    mat = b"material"
    builder.layout[mat] = (28, 5)
    coarse = builder.add_flat(mat, bytes(3 * 28), [0, 1, 2])
    pair = (0, 0)
    plan = SimpleNamespace(
        car=_car(),
        full_field=object(),
        panels={pair: SimpleNamespace(part=1)},
        label=str,
        place=Placement(0, 0),
        report={"panels": {}},
        _finish=Mock(),
    )
    plan._geometry = Mock(return_value={pair: [coarse]})
    plan.f2d = SimpleNamespace(NewSub=type(coarse))
    plan._merge = lambda b, p: DamagePlan._merge(plan, b, p)
    detail = vista.Replacement({"engine": pair}, [_draw("engine")], {coarse.uid})
    lods = {}
    with patch.object(vista, "_palette", return_value=(mat, {(20, 40, 60): (0.5, 0.5)}, 128)):
        DamagePlan.full_lod(plan, builder, lods, 4, 3, vista=detail, textures=object())
    assert lods[0][4] == [builder.subs[1]]
    assert lods[1][4] == [builder.subs[0]]
    assert builder.subs[0].base_vertex == builder.subs[1].base_vertex == 3
    assert coarse not in builder.subs
    assert plan._finish.call_args.kwargs == {"record_box": False}
    assert plan._finish.call_args.args[2] == pair


def test_budget_fallback_preserves_scene_and_driving_lods():
    car = _car(_draw("engine"))
    reduced = vista.without_detail(car)
    assert not reduced.scene.forzavista and car.scene.forzavista
    assert reduced.body is car.body and reduced.wheel is car.wheel
    assert reduced.scene.cockpit is car.scene.cockpit
    assert reduced.scene.exterior_backing is car.scene.exterior_backing


def test_chassis_variant_copies_keep_driving_ids_when_part_zero_changes():
    from dsfforza.convert import chassis_variants as variants

    def copies(delta):
        entries = [object() for _ in range(3)]
        counts = [2 + delta, 1, 3]
        allocated = []

        def fill(_stream, entry, parts, new_uid):
            draws = counts[entries.index(entry)] * len(parts)
            allocated.append([new_uid() for _ in range(draws)])
            return draws

        with (
            patch.object(variants, "child"),
            patch.object(variants, "_leaf"),
            patch.object(variants, "variant_parts", return_value={0: [1, 2], 1: [1], 2: [1]}),
            patch.object(variants, "_parts_lods", return_value=[[(4, range(counts[0]), [])]]),
            patch.object(variants, "fill_entry", side_effect=fill),
        ):
            variants.fill(None, *entries, b"test", log=Mock(), full_draw_delta=delta)
        ids = [uid for group in allocated for uid in group]
        assert len(set(ids)) == len(ids)
        return allocated[1:]

    assert copies(-1) == copies(0) == copies(2)


def test_variant_draw_count_matches_primitive_splits_and_reflection_twins():
    builder = Builder(b"test")
    mat = b"material"
    builder.layout[mat] = (28, 5)
    draw = builder.add_flat(mat, bytes(3 * 28), [0, 1, 2] * 65536)
    parts = {0: {4: [draw], 8: [draw]}, 1: {4: [draw]}}
    textures = SimpleNamespace(mul_to_refl={mat: b"reflect0"})
    count = vista.merged_count(parts, textures)
    builder.split_scene_draws(parts)
    assert count == 2 * len(parts[0][4]) == 4


def test_disc_full_lod_keeps_the_original_individual_and_merged_draws():
    pair = (0, 0)
    plan = SimpleNamespace(
        car=replace(_car(), scene=None),
        panels={pair: SimpleNamespace(part=1)},
        label=str,
        full_field=object(),
        report={"panels": {}},
    )
    individual = SimpleNamespace(index_count=6)
    merged = SimpleNamespace(index_count=6)
    plan._geometry = Mock(return_value={pair: [individual]})
    plan._merge = Mock(return_value=[merged])
    lods = {}
    with patch.object(vista, "_palette") as palette:
        for mask, lod in ((4, 3), (8, 4), (16, 5)):
            DamagePlan.full_lod(plan, object(), lods, mask, lod, textures=object())
            assert lods[0][mask] == [merged]
            assert lods[1][mask] == [individual]
        palette.assert_not_called()


def test_local_indices_fit_and_split_without_losing_faces():
    draws = [_draw("engine", 65538), _draw("engine", 3)]
    batches = list(vista.batches(draws))
    assert len(batches) == 2
    assert all(sum(len(d.positions) for d in batch) <= 65536 for batch in batches)
    assert sum(d.indices.size for batch in batches for d in batch) == 65541
    assert all(d.indices.max() < len(d.positions) for batch in batches for d in batch)


def test_paint_batches_leave_room_for_every_possible_seam_copy():
    live = replace(_draw("enginebay", 65535), rgb=None)
    batches = list(vista.batches([live, live]))
    assert sum(d.indices.size for batch in batches for d in batch) == 2 * 65535
    for batch in batches:
        assert sum(len(d.positions) + 2 * (d.indices.size // 3) for d in batch) <= 65536
        assert all(d.primary_paint and d.indices.max() < len(d.positions) for d in batch)


def test_full_entry_retry_precedes_any_driving_detail_reduction():
    from dsfforza.build import port_car

    car = _car(_draw("engine"), replace(_draw("enginebay"), rgb=None))
    car.body.append(SimpleNamespace(subsections=[SimpleNamespace(lod=i) for i in (1, 3, 4, 5)]))
    args = port_car.build_parser().parse_args(
        [
            "--dsf",
            "vanilla.sp",
            "--car",
            "test",
            "--host",
            "1",
            "--out",
            "unused.sp",
            "--vehicle-buffer",
            "--damage",
            "hull",
        ]
    )
    args.share_host_uids = True
    calls = []

    def convert(_stream, full, _ext, source, _dims, opts, **_kwargs):
        full["extra"] = bool(source.scene.forzavista)
        assert opts.host_free_hierarchy == args.host_free_hierarchy
        assert opts.retry_cache.setdefault("original_body", source.body) is car.body
        if full["extra"]:
            assert source.scene.forzavista[1].primary_paint
            opts.retry_cache["attempted_detail"] = True
        else:
            assert opts.retry_cache["attempted_detail"]
        calls.append((full["extra"], opts.cockpit, opts.brake_rotors, opts.brake_calipers, opts.lods))
        return {"damage": {"forzavista": {"parts": {"engine": 1}}} if full["extra"] else {}}

    def check(entry, _kind, *_args):
        return {}, ["over"] if entry.get("extra") else []

    with (
        patch.object(port_car.clone_vehicle, "make_clones", side_effect=lambda *_: [{}, {}, {}]),
        patch.object(port_car, "_shared_build_materials", return_value=({}, {})),
        patch.object(port_car.cockpit, "vsct_rig"),
        patch.object(port_car.forza2dsf, "convert", convert),
        patch.object(port_car, "_apply_post_convert", return_value={}),
        patch.object(port_car, "check_entry", check),
    ):
        for args.host_free_hierarchy in (False, True):
            calls.clear()
            port_car.build_car(None, [], 1, 2, car, None, args, {}, {0: 1, 1: 1}, Mock(), game="FH4")
            assert calls == [(detail, True, True, True, {4: 3, 8: 4, 16: 5}) for detail in (True, False)]
