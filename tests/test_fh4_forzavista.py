"""FH4 opening-panel detail must never enter the driving views."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from dsfforza.convert import fh4, fh4_aero, fh4_emblems, fh4_needles, fh4_paint, forza2dsf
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


def _strut_scene():
    parents = {"GrannyRootBone": None, "root": "GrannyRootBone"}
    for lid in ("boneHood", "boneTrunk"):
        parents["root_" + lid] = "root"
        parents[lid] = "root_" + lid
        parents[lid + "StrutAim"] = lid
        parents[lid + "StrutArm"] = lid + "StrutAim"
        parents[lid + "StrutBase"] = "root_" + lid
    bones = {name: SimpleNamespace(parent=parent) for name, parent in parents.items()}
    return SimpleNamespace(name="GrannyRootBone", bones=bones, basis=np.eye(4))


def _lid_clip(lid="boneHood", *extra):
    rotation = SimpleNamespace(controls=np.array([[0, 0, 0, 1], [1, 0, 0, 0], [0, 0, 0, 1]]))
    tracks = {name: SimpleNamespace(orientation=rotation) for name in (lid, *extra)}
    return SimpleNamespace(basis=np.eye(4), tracks=tracks)


def _strut_candidates(parts, skeleton, *clips):
    archive = object()
    lib = SimpleNamespace(index={part[1].attachment[1]: (archive, "model") for part in parts}, resolve=str)
    with (
        patch.object(fh4_needles, "_scene", return_value=skeleton),
        patch.object(fh4_aero, "_read_clip", side_effect=clips),
        patch.object(vista, "_touches_bay", return_value=True),
    ):
        return [name for name, _, _ in vista.candidates(parts, strut_owner=vista._strut_resolver(lib))]


def test_strut_gr2_parent_chain_distinguishes_lid_and_fixed_mount():
    for name, lid, mount in (("hoodliner", "boneHood", "hoodmount"), ("trunkliner", "boneTrunk", "trunkmount")):
        parts = [_model(name, bone=lid + "Strut" + suffix) for suffix in ("Arm", "Aim", "Base")]
        parts.append(_model(name, bone=lid + "StrutBase", skin=1))
        found = _strut_candidates(parts, _strut_scene(), _lid_clip(lid), _lid_clip(lid))
        assert found == [name, name, mount]
        plan = SimpleNamespace(
            car=_car(*map(_draw, found)),
            chassis=(0, 0),
            panels={(0, 0): SimpleNamespace(part=1)},
            _first=lambda _: None,
        )
        picked = vista.replacement(plan, 4, object())
        assert picked.owners == {mount: (0, 0)}
        assert [draw.assembly for draw in picked.draws] == [mount]
        bay = SimpleNamespace(assembly="enginebay" if name == "hoodliner" else "trunkbay")
        assert not picked.separate([SimpleNamespace(subsections=[bay])], {id(bay): 1})


def test_only_explicit_rigid_hinge_bases_on_root_are_mounts():
    base, mixed, unrelated = (_model("hoodliner") for _ in range(3))
    base[1].meshes[0].name = "hoodLinerHingeBaseL_a_LODS|hoodLinerHingeBaseR_a_LODS"
    mixed[1].meshes[0].name = "hoodLinerHingeBaseL_a_LODS|hoodLinerHingeUpperR_a_LODS"
    parts = [base, mixed, unrelated]
    assert _strut_candidates(parts, _strut_scene(), _lid_clip(), _lid_clip()) == ["hoodmount"]
    assert not _strut_candidates(parts, _strut_scene(), _lid_clip(), _lid_clip("boneHood", "root"))
    assert not _strut_candidates(parts, _strut_scene(), None, _lid_clip())


def test_strut_lid_branch_does_not_admit_a_rigid_upper_arm():
    arm = _model("hoodliner", bone="boneHoodStrutArm")
    arm[1].meshes[0].name = "hoodLinerHingeUpperL_a_LODS"
    assert not _strut_candidates([arm], _strut_scene(), _lid_clip(), _lid_clip())


def test_mount_requires_real_contact_even_when_driving_engine_keeps_its_bay():
    base = _model("trunkliner", bone="boneTrunkStrutBase")
    bay = _model("enginebay", mask=3)
    bay[1].materials = [SimpleNamespace(name="frame")]
    parts = [_model("engine", mask=2), bay, base]
    floor = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=float)
    foot = np.array([[0.2, 0.2, -1], [0.2, 0.2, 1], [0.3, 0.3, 1]])

    def decode(model, _mesh):
        return (floor if model is bay[1] else foot), None, None, np.arange(3)

    with patch.object(fh4, "decode", side_effect=decode):
        assert not list(vista.candidates(parts))
        resolve = Mock(return_value="trunkmount")
        assert [n for n, _, _ in vista.candidates(parts, strut_owner=resolve)] == ["trunkmount"]
        foot[:, :2] += 0.5  # Still inside the box, outside the triangle.
        assert not list(vista.candidates(parts, strut_owner=resolve))
        foot[:, :2] -= 0.5
        foot[:, 2] += 2  # Extending an edge to an infinite ray would hit.
        assert not list(vista.candidates(parts, strut_owner=resolve))


def test_strut_own_or_inherited_track_in_either_direction_disqualifies_only_its_branch():
    parts = [_model("hoodliner", bone="boneHoodStrut" + suffix) for suffix in ("Arm", "Aim", "Base")]
    for bone, expected in (
        ("boneHoodStrutArm", ["hoodliner", "hoodmount"]),
        ("boneHoodStrutAim", ["hoodmount"]),
        ("boneHoodStrutBase", ["hoodliner", "hoodliner"]),
        ("root_boneHood", []),
        ("root", []),
        ("GrannyRootBone", []),
    ):
        moving = _lid_clip("boneHood", bone)
        for clips in ((moving, _lid_clip()), (_lid_clip(), moving)):
            assert _strut_candidates(parts, _strut_scene(), *clips) == expected


def test_strut_requires_matching_lid_bay_and_complete_motion_evidence():
    parts = [_model("hoodliner", bone="boneHoodStrutAim"), _model("hoodliner", bone="boneHoodStrutBase")]
    wrong = [_model("hoodliner", bone="boneTrunkStrutAim"), _model("hoodliner", bone="boneTrunkStrutBase")]
    assert not _strut_candidates(wrong, _strut_scene(), _lid_clip(), _lid_clip())
    static = _lid_clip()
    static.tracks["boneHood"].orientation.controls[:] = [0, 0, 0, 1]
    different_basis = _lid_clip()
    different_basis.basis[2, 2] = -1
    for invalid in (None, _lid_clip("boneTrunk"), static, different_basis):
        assert not _strut_candidates(parts, _strut_scene(), invalid, _lid_clip())
        assert not _strut_candidates(parts, _strut_scene(), _lid_clip(), invalid)
    missing = _strut_scene()
    del missing.bones["root_boneHood"]
    assert not _strut_candidates(parts, missing, _lid_clip(), _lid_clip())
    with patch.object(fh4_needles, "_scene", side_effect=ValueError("missing or corrupt skeleton")):
        model = parts[0][1]
        archive = object()
        lib = SimpleNamespace(index={model.attachment[1]: (archive, "model")}, resolve=str)
        with patch.object(fh4_aero, "_read_clip", return_value=_lid_clip()):
            assert not list(vista.candidates(parts, strut_owner=vista._strut_resolver(lib)))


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
    art = replace(_draw("engine"), rgb=None, uv=np.zeros((3, 2)), tile=np.zeros((32, 32, 4), np.uint8))
    car = _car(_draw("engine"), art)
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


def _art_material(shader, values, paths):
    fields = {k: SimpleNamespace(value=v, type=0) for k, v in values.items()}
    for key, path in paths.items():
        fields[key] = SimpleNamespace(path=f"Game:/Media/cars/test/textures/{path}/swatches/art.swatchbin")
    params = SimpleNamespace(shader_name=shader, parameters=fields)
    return SimpleNamespace(name="unrelated_slot_name", params=params)


def test_symbol_alpha_and_linear_clamp_without_light_controller():
    em = fh4_emblems
    values = {
        vista._SYMBOL_COLOUR: False,
        vista._SYMBOL_LIGHT: False,
        em.MULTIPLIER: (0, 0.5, 0, 1),
        em.BADGE_DIFFUSE_TILING: (2, 1),
    }
    mat = _art_material("int_symbols", values, {em.BADGE_DIFFUSE_MAP: "livery"})
    rgb = np.array([[[0, 0.5, 1], [0, 0.5, 1]]])
    mask = np.array([[0, 179]], np.uint8)
    with patch.object(vista.cal, "_decode_diffuse_lin", return_value=(rgb, mask)):
        rgba, scale = vista.artwork({}, mat, {})
        assert scale == (2, 1)
        assert tuple(rgba[0, 1, :3]) == vista.reflectance((0.02, 0.5, 0.75), (0, 0.5, 0))
        np.testing.assert_array_equal(rgba[:, :, 3], mask)
        for key in (vista._SYMBOL_LIGHT, vista._SYMBOL_COLOUR):
            mat.params.parameters[key].value = True
            assert vista.artwork({}, mat, {}) is None
            mat.params.parameters[key].value = False


def test_sticker_coverage_requires_the_active_shader_binding():
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BADGE_METAL_SWITCH: False,
        vista._MAP_TILING: (1, 1),
        2475239088: (0, 0, 0, 1),
    }
    mat = _art_material("int_ch1diffusemap", values, {vista._MAP_TEXTURE: "symbols"})
    rgb = np.full((1, 1, 3), 0.5)
    alpha = np.array([[128]], np.uint8)
    with patch.object(vista.cal, "_decode_diffuse_lin", return_value=(rgb, alpha)) as read:
        image, _ = vista.artwork({}, mat, {})
        assert tuple(image[0, 0]) == (188, 188, 188, 128)
        assert read.call_args.args[1] == mat.params.parameters[vista._MAP_TEXTURE].path
        mat.params.parameters[em.USE_OPACITY].value = False
        assert vista.artwork({}, mat, {}) is None
        del mat.params.parameters[em.USE_OPACITY]
        assert vista.artwork({}, mat, {}) is None
        mat.params.shader_name = "int_simpleglass"
        assert vista.artwork({}, mat, {}) is None
        read.assert_called_once()


def test_normal_alpha_badge_and_separate_red_mask():
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BADGE_METAL_SWITCH: True,
        em.BADGE_NORMAL_TILING: (1, 1),
        em.COLOUR: (1, 0.5, 0, 1),
        em.MULTIPLIER: (0.5, 1, 0, 1),
    }
    mat = _art_material("badge_simplemetal", values, {em.BADGE_NORMAL_MAP: "mfr"})
    mask = np.array([[255, 0]], np.uint8)
    with patch.object(vista.cal, "_decode_mask_channel", return_value=mask) as read:
        rgba, _ = vista.artwork({}, mat, {})
        assert read.call_args.kwargs["channel"] == 3
        np.testing.assert_array_equal(rgba[0], [[188, 188, 0, 255], [188, 188, 0, 0]])
        values.update({vista._NDO_DIFFUSE: False, em.TILING: (1, 1), 1559741323: (1, 1, 1), 2395847380: (0, 0, 1)})
        mat = _art_material("int_ch1_normdiffuseopacity", values, {em.OPACITY: "symbols"})
        rgba, _ = vista.artwork({}, mat, {})
        assert read.call_args.kwargs["channel"] == 0
        assert tuple(rgba[0, 0]) == (0, 0, 255, 255)
        mat.params.parameters[vista._NDO_DIFFUSE].value = True
        assert vista.artwork({}, mat, {}) is None
        mat.params.parameters[vista._NDO_DIFFUSE].value = False
        mat.params.parameters[em.OPACITY].path = "Game:/Media/cars/_library/textures/screws/swatches/x.swatchbin"
        assert vista.artwork({}, mat, {}) is None


def test_badge_coverage_is_independent_of_the_diffuse_alpha_f0_weight():
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BASE_MAP: True,
        em.DIFFUSE_MAP: False,
        em.LERP: True,
        em.BADGE_NORMAL_TILING: (1, 1),
        em.BADGE_DIFFUSE_TILING: (1, 1),
        em.COLOUR: (1, 1, 1, 1),
        em.MULTIPLIER: (1, 1, 1, 1),
        em.FIRST: (0, 0, 0, 1),
    }
    mat = _art_material("badge_ch1difnormglossao", values, {em.BADGE_NORMAL_MAP: "mfr", em.BADGE_DIFFUSE_MAP: "mfr"})
    mat.params.parameters[em.COLOUR].type = 1
    colour = np.full((1, 2, 3), 0.5)
    with (
        patch.object(vista.cal, "_decode_diffuse_lin", return_value=(colour, np.array([[0, 255]], np.uint8))),
        patch.object(vista.cal, "_decode_mask_channel", return_value=np.array([[147, 67]], np.uint8)),
    ):
        rgba, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(rgba[0], [[188, 188, 188, 147], [255, 255, 255, 67]])
        mat.params.parameters[em.BADGE_NORMAL_TILING].value = (2, 1)
        assert vista.artwork({}, mat, {}) is None


def test_art_does_not_displace_geometry_or_attach_to_a_different_model():
    art = _model("engine", render_pass=0x38)
    opaque = _model("engine")
    opaque[1].materials = [SimpleNamespace(name="frame")]
    xyz = np.eye(3)
    with (
        patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))),
        patch.object(vista, "swatch", return_value=(1, 2, 3)),
        patch.object(vista, "artwork") as decode,
    ):
        draws = []
        vista.collect(SimpleNamespace(ns={}), [opaque, art], draws)
        decode.assert_not_called()
        assert len(draws) == 1 and draws[0].tile is None


def test_only_fully_clipped_draws_are_discarded():
    part = _model("engine")
    model = part[1]
    model.materials = [
        SimpleNamespace(name="housing"),
        SimpleNamespace(name="badge", params=SimpleNamespace(shader_name="int_symbols")),
    ]
    model.meshes.append(SimpleNamespace(**dict(vars(model.meshes[0]), material_id=1, render_pass=0x38)))
    model.uvs = [[(0, 0), (1, 0), (1, 1)]]
    xyz = np.eye(3)
    tile = np.full((32, 32, 4), 127, np.uint8)
    with (
        patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))),
        patch.object(vista, "swatch", return_value=(1, 2, 3)),
        patch.object(vista, "artwork", return_value=(tile, (1, 1))),
    ):
        draws = []
        vista.collect(SimpleNamespace(ns={}), [part], draws)
        assert len(draws) == 1
        tile[0, 0, 3] = 128
        draws = []
        vista.collect(SimpleNamespace(ns={}), [part], draws)
        assert len(draws) == 2 and draws[1].uv is not None


def test_dual_surface_uses_diffuse_alpha_and_gloss_red_independently():
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BASE_MAP: True,
        em.DIFFUSE_MAP: False,
        em.LERP: True,
        em.BADGE_DIFFUSE_TILING: (1, 1),
        1711498804: (1, 1),
        1525282501: (0, 0, 0),
        em.COLOUR: (1, 1, 1),
        1535809763: (0, 0, 1),
        1141578547: (1, 0, 0),
    }
    paths = {em.BADGE_DIFFUSE_MAP: "symbols", em.GLOSS: "screws"}
    mat = _art_material("int_ch1_dualsurface_diffuse", values, paths)
    with (
        patch.object(vista.cal, "_decode_diffuse_lin", return_value=(np.full((1, 2, 3), 0.5), np.array([[243, 1]]))),
        patch.object(vista.cal, "_decode_mask_channel", return_value=np.array([[0, 255]], np.uint8)),
    ):
        rgba, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(rgba[0], [[0, 0, 255, 243], [255, 188, 188, 1]])
        mat.params.parameters[em.BASE_MAP].value = False
        assert vista.artwork({}, mat, {}) is None


def test_layered_badge_diffuse_alpha_is_weight_not_coverage():
    em = fh4_emblems
    values = {
        3417561480: True,
        145932671: True,
        vista._NDO_DIFFUSE: True,
        em.MULTIPLIER: (0.5, 0, 0),
        em.FIRST: (0, 0.5, 0),
        em.BADGE_NORMAL_TILING: (1, 1),
    }
    mat = _art_material(vista._CLC, values, {em.BADGE_NORMAL_MAP: "mfr", em.BADGE_DIFFUSE_MAP: "mfr"})
    alpha = np.array([[0, 127, 128, 255]], np.uint8)
    mix = np.array([[0, 0, 255, 255]], np.uint8)
    rgb = np.ones((1, 4, 3))
    with (
        patch.object(vista.cal, "_decode_mask_channel", return_value=alpha) as read,
        patch.object(vista.cal, "_decode_diffuse_lin", return_value=(rgb, mix)),
    ):
        tile, scale = vista.artwork({}, mat, {})
        assert scale == (1, 1) and read.call_args.kwargs["channel"] == 3
        np.testing.assert_array_equal(tile[0, :, 3], [0, 126, 129, 255])
        assert tuple(tile[0, 0, :3]) == (188, 0, 0)
        assert tuple(tile[0, 3, :3]) == vista.reflectance((0.75,) * 3, (0, 0.5, 0))
        for key in (3417561480, 145932671):
            mat.params.parameters[key].value = False
            assert vista.artwork({}, mat, {}) is None
            mat.params.parameters[key].value = True
        mat.params.parameters[em.BADGE_NORMAL_TILING].value = (2, 1)
        assert vista.artwork({}, mat, {}) is None


def test_two_metal_badge_nests_the_two_red_masks():
    em = fh4_emblems
    mat = _art_material(
        vista._TWO_METALS,
        {
            3417561480: True,
            vista._NDO_DIFFUSE: False,
            1661209993: (0, 0, 0.5),
            2764571043: (1, 0, 0),
            em.MULTIPLIER: (0, 1, 0),
            em.FIRST: (0, 0, 0),
            em.BADGE_NORMAL_TILING: (1, 1),
            734603102: (1, 1),
            4223801439: (1, 1),
        },
        {em.BADGE_NORMAL_MAP: "mfr", 70589296: "mfr", 1944199385: "mfr"},
    )
    masks = np.array([[[255, 255, 255]], [[255, 0, 255]], [[0, 255, 255]]], np.uint8)
    with patch.object(vista.cal, "_decode_mask_channel", side_effect=masks) as read:
        tile, _ = vista.artwork({}, mat, {})
        assert [c.kwargs["channel"] for c in read.call_args_list] == [3, 0, 0]
        np.testing.assert_array_equal(tile[0], [[255, 0, 0, 255], [0, 255, 0, 255], [0, 0, 188, 255]])


def test_rtint_dnu_and_metal_badges_have_different_endpoints():
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BASE_MAP: False,
        em.DIFFUSE_MAP: False,
        em.LERP: True,
        em.BASE_COLOUR: (0, 0, 1),
        em.FIRST: (1, 0, 0),
        em.MULTIPLIER: (0, 1, 0),
        em.COLOUR: (0.5, 0.5, 0.5),
        em.BADGE_NORMAL_TILING: (2, 1),
        1711498804: (2, 1),
    }
    for shader, expected in [
        (vista._RTINT, [[188, 0, 0, 55], [0, 255, 255, 255]]),
        (vista._DNU, [[255, 0, 255, 55], [0, 188, 255, 255]]),
        (vista._LOCAL_AO, [[255, 0, 0, 55], [0, 188, 0, 255]]),
    ]:
        mat = _art_material(shader, values, {em.BADGE_NORMAL_MAP: "mfr", em.GLOSS: "mfr"})
        with patch.object(vista.cal, "_decode_mask_channel", side_effect=np.array([[[55, 255]], [[0, 255]]], np.uint8)):
            tile, scale = vista.artwork({}, mat, {})
            assert scale == (2, 1)
            np.testing.assert_array_equal(tile[0], expected)
        mat.params.parameters[em.DIFFUSE_MAP].value = True
        assert vista.artwork({}, mat, {}) is None


def test_grilles_use_their_own_alpha_switch_and_clean_metal_path():
    em = fh4_emblems
    values = {
        1955064695: True,
        1230746363: -360,
        em.BADGE_NORMAL_TILING: (18, 25),
        em.BADGE_METAL_SWITCH: True,
        2475239088: (1, 0, 0),
        em.BASE_COLOUR: (0, 0.5, 0),
    }
    alpha = np.array([[0, 255]], np.uint8)
    with patch.object(vista.cal, "_decode_mask_channel", return_value=alpha):
        for shader in vista._GRILLES:
            mat = _art_material(shader, values, {em.BADGE_NORMAL_MAP: "grilles"})
            tile, scale = vista.artwork({}, mat, {})
            assert scale == (18, 25)
            assert tuple(tile[0, 1]) == (255, 0, 0, 255)
            assert tuple(tile[0, 0]) == (0 if shader == "ext_grille" else 255, 0, 0, 0)
            mat.params.parameters[em.BADGE_METAL_SWITCH].value = False
            tile, _ = vista.artwork({}, mat, {})
            assert tuple(tile[0, 1, :3]) == vista.reflectance((0, 0.5, 0), (0.04,) * 3)
            mat.params.parameters[1955064695].value = False
            assert vista.artwork({}, mat, {}) is None
        values[1230746363] = 45
        assert vista.artwork({}, _art_material("ext_grille", values, {em.BADGE_NORMAL_MAP: "grilles"}), {}) is None


def test_ch1_map_and_ch2_separate_opacity_use_distinct_switches():
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BASE_MAP: True,
        em.DIFFUSE_MAP: False,
        em.OVERLAY: False,
        em.LERP: False,
        em.COLOUR: (1, 1, 1),
        em.MULTIPLIER: (0, 0, 0),
        524203945: (1, 0, 1),
        em.BADGE_DIFFUSE_TILING: (1, 2),
    }
    mat = _art_material(vista._CH1, values, {em.EMISSION_MAP: "globaltextures", em.BADGE_DIFFUSE_MAP: "livery"})
    mask = np.array([[170]], np.uint8)
    with patch.object(vista.cal, "_decode_diffuse_lin", return_value=(np.ones((1, 1, 3)), mask)):
        assert vista.artwork({}, mat, {}) is None
        mat.params.parameters[em.EMISSION_MAP].path = "globaltextures/swatches/flatcolor_maskonechnblack_x.swatchbin"
        tile, scale = vista.artwork({}, mat, {})
        assert scale == (1, 2) and tuple(tile[0, 0]) == (*vista.reflectance((0.75, 0, 0.75), (0, 0, 0)), 170)
        for key in (em.OVERLAY, em.DIFFUSE_MAP, em.LERP):
            mat.params.parameters[key].value = True
            assert vista.artwork({}, mat, {}) is None
            mat.params.parameters[key].value = False
    values.update(
        {
            2680666280: True,
            1873099624: False,
            1870714593: False,
            582772019: False,
            2964886654: 5,
            3436818853: 6,
            4015836681: (0, 0, 1),
        }
    )
    mat = _art_material("int_ch2diffnormglossalpha", values, {em.OPACITY: "nets"})
    with patch.object(vista.cal, "_decode_mask_channel", return_value=mask) as read:
        tile, scale = vista.artwork({}, mat, {})
        assert read.call_args.kwargs["channel"] == 0
        assert scale == (5, 6) and tuple(tile[0, 0]) == (0, 0, 255, 170)
        mat.params.parameters[1873099624].value = True
        assert vista.artwork({}, mat, {}) is None


def test_simple_surface_uses_separate_mask_and_red_coverage():
    em = fh4_emblems
    fields = {
        em.USE_OPACITY: True,
        em.TILING: (1, 1),
        574333161: (1, 1),
        1457362472: True,
        em.LERP: True,
        1992206344: (1, 0, 0),
        4015836681: (0, 1, 0),
        em.FIRST: (0, 0, 1),
        em.MULTIPLIER: (1, 0, 0),
        3222774398: (0.5, 1, 1),
    }
    mat = _art_material(vista._SIMPLE, fields, {em.OPACITY: "screws", 1362743256: "mask"})
    masks = np.array([[[7, 200]], [[0, 255]]], np.uint8)
    with patch.object(vista.cal, "_decode_mask_channel", side_effect=masks):
        tile, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(tile[0], [[255, 0, 255, 7], [188, 255, 0, 200]])
    mat.params.parameters[574333161].value = (1, 2)
    with patch.object(vista.cal, "_decode_mask_channel", side_effect=masks):
        assert vista.artwork({}, mat, {}) is None


def test_full_period_preserves_uv1_and_does_not_displace_other_crops():
    xyz = np.eye(3)
    rgba = np.ones((64, 64, 4), np.uint8)
    uv = np.array([[0.0, 0.0], [0.0, 1.0], [1.0, 0.0]])
    model = SimpleNamespace(uvs=[[(0, 0)] * 3, uv])
    with patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))), patch.object(fh4, "SIZE", 64):
        (repeat,) = vista._art_draws("engine", model, object(), (rgba, (3, 2)), channel=1, tiled=True)
        assert repeat.repeat and repeat.tile is rgba
        np.testing.assert_array_equal(np.diff(repeat.uv[repeat.indices], axis=0), np.diff(uv, axis=0) * (3, -2))
        (padded,) = vista._art_draws("engine", model, object(), (rgba, (1, 1)), channel=1)
        assert padded.repeat
        crop = replace(repeat, repeat=False, uv=uv * 64)
        pages = list(vista._pages([crop, repeat, crop]))
        assert len(pages) == 3 and all(len(d) == 1 for d, _ in pages)
        np.testing.assert_array_equal(pages[-1][0][0].uv, repeat.uv)
        assert pages[-1][1] is rgba
        model.uvs.pop()
        assert not list(vista._art_draws("engine", model, object(), (rgba, (1, 1)), channel=1))


def test_private_cutout_installs_matching_full_colour_and_depth_passes():
    from pathlib import PureWindowsPath

    from tests.test_decals import _template
    from tests.test_lamp_shaders import _container, _leaf

    from dsfforza.convert import decal_shaders as fx
    from dsfforza.formats import chnk, dds, upvh

    tex = _container("TEXC", [_leaf("DXTC", b"source"), _leaf("UIDC", b"original")])
    drsp = _container("DRSP", [tex])
    full = _container("VEHC", [_container("MDXN", [drsp])])
    plan = SimpleNamespace(_entries=(None, full, None, None))
    builder = Builder(b"test")
    tile = np.full((32, 32, 4), 255, np.uint8)
    tile[:, :16, 3] = 0
    item = replace(_draw("engine"), rgb=None, uv=np.array([[8, 8], [8, 12], [24, 16]]), tile=tile)
    textures = SimpleNamespace(_lights_template=None)
    assert vista._install_art(builder, plan, textures, [item]) == []
    assert drsp.children == [tex]
    textures._lights_template = _template()
    [(mapped, uid, size)] = vista._install_art(builder, plan, textures, [item])
    np.testing.assert_array_equal(mapped[0].uv, item.uv / 32)
    assert builder.layout[uid] == (32, 5)
    original, private, maco = drsp.children
    assert chnk.child(original, "DXTC").payload == b"source"
    blob = chnk.child(private, "DXTC").payload
    assert len(blob) == size and blob[84:88] == b"DXT5"
    _, _, pixels = dds.decode_dds(blob)
    np.testing.assert_array_equal(np.frombuffer(pixels, np.uint8).reshape(tile.shape)[:, :, 3], tile[:, :, 3])
    name = PureWindowsPath(chnk.child(maco, "MATX").payload.decode().rstrip("\x00")).name
    programs = set(fx.UIDS.values())
    assert upvh._check_decal_maco(None, 0, name, maco, programs, programs) == ([], [])


def test_uv_crop_preserves_wrapped_samples_gradients_and_reader_offset():
    # Two triangles sharing a vertex but centred in different repeats.
    xyz = np.eye(5, 3)
    indices = np.array([0, 1, 2, 2, 3, 4])
    uv = np.array([[0.85, 0.3], [0.85, 0.6], [1, 0.5], [1.2, 0.6], [1.2, 0.3]])
    model = SimpleNamespace(uvs=[[(0, 0)] + [(u / 2, 1 - v) for u, v in uv]])
    sheet = np.arange(64 * 128 * 4, dtype=np.uint8).reshape(64, 128, 4)
    with patch.object(fh4, "decode", return_value=(xyz, xyz, 1, indices)):
        draws = list(vista._art_draws("engine", model, object(), (sheet, (2, 1))))
    mapped, atlas = vista._atlas(draws)
    assert sum(d.indices.size for d in mapped) == 6
    for d in mapped:
        for tri in d.indices.reshape(-1, 3):
            source = uv[indices[:3] if d.positions[tri[0], 0] else indices[3:]]
            pixels = d.uv[tri] * atlas.shape[1::-1]
            np.testing.assert_allclose(np.diff(pixels, axis=0), np.diff(source, axis=0) * (128, 64))
            x, y = np.floor(pixels.mean(axis=0)).astype(int)
            u, v = np.floor(source.mean(axis=0) * (128, 64)).astype(int)
            np.testing.assert_array_equal(atlas[y, x], sheet[v % 64, u % 128])
    assert all(d.tile is not None for d in draws)


def test_artwork_gets_panel_binding_and_seam_reservation_in_both_modes():
    pair = (2, 3)
    coords = np.array([[0.1, 0.2], [0.5, 0.6], [0.7, 0.8]])
    item = replace(_draw("engine"), positions=np.eye(3), rgb=None, uv=coords)
    assert not item.primary_paint and vista._span(item) == 5
    for host_free in (False, True):
        plan = _paint_plan(pair, host_free=host_free)
        builder = Builder(b"test")
        uid = b"artwork0"
        builder.layout[uid] = (32, 5)
        panels = {}
        with (
            patch.object(vista, "_install_art", return_value=[([item], uid, 123)]),
            patch.object(vista, "_palette") as palette,
        ):
            vista.Replacement({"engine": pair}, [item]).install(plan, builder, panels, object())
        palette.assert_not_called()
        assert plan.report["forzavista"]["parts"]["engine"]["artwork_triangles"] == 1
        assert plan.report["forzavista"]["parts"]["engine"]["paint_triangles"] == 0
        merged = plan._merge(builder, panels)
        assert merged[0].material == uid and builder.indices[:3] == builder.indices[3:]
        for idx, expected in zip(builder.indices[:3], coords, strict=True):
            buf = builder.buffers[32]
            np.testing.assert_array_equal(np.frombuffer(buf, "<f2", 2, idx * 32 + 8), expected.astype("<f2"))
            assert tuple(buf[idx * 32 + 16 : idx * 32 + 18]) == pair


def test_missing_uvs_or_excessive_span_leave_the_opaque_geometry_alone():
    xyz = np.eye(3)
    sheet = np.zeros((32, 32, 4), np.uint8)
    model = SimpleNamespace(uvs=[])
    with patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))):
        assert not list(vista._art_draws("engine", model, object(), (sheet, (1, 1))))
        model.uvs = [[(0, 0), (0, 1), (1, 0)]]
        assert not list(vista._art_draws("engine", model, object(), (sheet, (np.nan, 1))))
        assert not list(vista._art_draws("engine", model, object(), (sheet, (fh4.SIZE / 32, 1))))
        draws = list(vista._art_draws("engine", model, object(), (sheet, (1, 1))))
    with patch.object(fh4, "SIZE", 32):
        assert vista._atlas(draws) == ([], None)
    assert len(draws) == 1 and draws[0].tile is not None


def test_large_artwork_split_keeps_matching_uvs():
    count = 65538
    coords = np.arange(count * 2).reshape(count, 2)
    item = replace(_draw("engine", count), rgb=None, uv=coords)
    batches = list(vista.batches([item]))
    assert len(batches) > 1
    assert all(sum(vista._span(d) for d in batch) <= 65536 for batch in batches)
    np.testing.assert_array_equal(np.vstack([d.uv[d.indices] for batch in batches for d in batch]), coords)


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


def test_repeated_mesh_splits_only_when_half_precision_would_lose_a_texel():
    xyz = np.eye(3)
    normals = np.tile([0.0, 1.0, 0.0], (3, 1))
    rgba = np.zeros((256, 512, 4), np.uint8)
    uv = np.array([[0.12, 0.25], [15.002, 0.25], [0.12, 1.5]])
    draw = vista._periodic("engine", xyz, normals, np.arange(3).reshape(1, 3), uv[None], rgba)
    assert draw.indices.size > 3 and draw.repeat
    # Position on this unit simplex is the barycentric coordinate.
    residual = draw.positions @ uv - draw.uv
    for tri in draw.indices.reshape(-1, 3):
        np.testing.assert_allclose(residual[tri], np.tile(np.rint(residual[tri[0]]), (3, 1)), atol=1e-12)
    assert np.all(np.abs(draw.uv - draw.uv.astype(np.float16)) * (512, 256) <= 0.5)
    a, b, c = draw.positions[draw.indices.reshape(-1, 3)].transpose(1, 0, 2)
    np.testing.assert_allclose(np.cross(b - a, c - a).sum(axis=0), np.ones(3))
    np.testing.assert_allclose(draw.normals, np.tile([0.0, 1.0, 0.0], (len(draw.positions), 1)))


def test_normal_opacity_uses_alpha_and_constant_specular_product():
    em = fh4_emblems
    mat = _art_material(
        vista._NORM,
        {
            em.USE_OPACITY: True,
            1472405926: (0, 0, 1),
            em.COLOUR: (0.5, 0.5, 0),
            2475239088: (1, 0, 0),
            em.BADGE_NORMAL_TILING: (1, 2),
        },
        {em.BADGE_NORMAL_MAP: "stitch"},
    )
    with patch.object(vista.cal, "_decode_mask_channel", return_value=np.array([[123]], np.uint8)) as read:
        tile, scale = vista.artwork({}, mat, {})
        assert read.call_args.kwargs["channel"] == 3
        assert scale == (1, 2) and tuple(tile[0, 0]) == (188, 0, 255, 123)
        del mat.params.parameters[2475239088]
        assert vista.artwork({}, mat, {}) is None
