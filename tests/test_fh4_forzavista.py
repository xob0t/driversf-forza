"""FH4 opening-panel detail in the full and player exterior entries."""

import struct
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from tests.test_fh4_emblems import bc7

from dsfforza.convert import fh4, fh4_aero, fh4_badge_bake, fh4_emblems, fh4_needles, fh4_paint, forza2dsf
from dsfforza.convert import fh4_forzavista as vista
from dsfforza.convert.damage.core import Box
from dsfforza.convert.damage.mesh_fields import DECAL_CLEAN_UV1
from dsfforza.convert.damage.plan import DamagePlan
from dsfforza.convert.dsf_common import PAINT, PAINT_LOD1, Placement
from dsfforza.convert.dsf_materials import PAINT_TEXEL_UV
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.convert.forza2dsf.car import ForzaCar, SceneInputs
from dsfforza.formats import dds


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
    plan = _paint_plan((0, 0), host_free=True)
    plan.car = _car(*(_draw(a) for a, _, _ in vista.candidates(models)))
    full = vista.replacement(plan, 4, object())
    exterior = vista.replacement(plan, 2, object(), full=full)
    engine, bay, trunk = [SimpleNamespace(assembly=a) for a in ("engine", "enginebay", "trunkbay")]
    triangles = {id(engine): 1, id(bay): 2, id(trunk): 3}
    exterior.separate([SimpleNamespace(subsections=[engine, bay, trunk])], triangles)
    assert triangles == {id(engine): 1, id(bay): 2}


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
    names = [
        "ID01_carPaint",
        "ID21_carPaint",
        "carpaint|enginebay_a",
        "carpaint_interior",
        "carpaint_interior_sec",
        "hood",
        "mapped",
        "unbound",
    ]
    model.materials = [
        SimpleNamespace(name=name, params=SimpleNamespace(shader_name="carpaint_standard", parameters=fields))
        for name in names
    ]
    model.materials[3].params.shader_name = "carpaint_standard_interior"
    model.materials[4].params.shader_name = "carpaint_standard_interior"
    model.materials[6].params.parameters = fields | {keys.CH1DiffuseTextureSwitchBool: SimpleNamespace(value=True)}
    model.meshes = [SimpleNamespace(**dict(vars(model.meshes[0]), material_id=i)) for i in range(len(names))]
    attachment = SimpleNamespace(path="bay", paint_flags=dict(zip(names[:-1], [1, 0, 1, 1, 256, 4, 1], strict=True)))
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
    assert [d.rgb for d in draws] == [None, fixed, None, None, fixed, None, fixed, fixed]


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
        with patch.object(
            vista, "_palette", return_value=(private, {fixed.rgb: (0.5, 0.5)}, vista._Texture(b"palette0", 128))
        ) as palette:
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


def test_exterior_requires_full_detail_and_uses_the_same_panel_owners():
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
    picked.coarse.add(b"fullonly")
    exterior = vista.replacement(plan, 2, object(), full=picked)
    assert exterior.owners == picked.owners and not exterior.coarse
    assert vista.replacement(plan, 2, None, full=picked) is None
    assert vista.replacement(plan, 8, object(), full=picked) is None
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
    with patch.object(
        vista, "_palette", return_value=(mat, {(20, 40, 60): (0.5, 0.5)}, vista._Texture(b"palette0", 128))
    ):
        DamagePlan.full_lod(plan, builder, lods, 4, 3, vista=detail, textures=object())
    assert lods[0][4] == [builder.subs[1]]
    assert lods[1][4] == [builder.subs[0]]
    assert builder.subs[0].base_vertex == builder.subs[1].base_vertex == 3
    assert coarse not in builder.subs
    assert plan._finish.call_args.kwargs == {"record_box": False}
    assert plan._finish.call_args.args[2] == pair


def test_exterior_drops_bundled_photo_before_merge_and_finishes_live_paint():
    pair = (2, 3)
    plan = _paint_plan(pair, host_free=True)
    plan.ext_field = SimpleNamespace(local=set(), uv1=None)
    plan.car = _car(replace(_draw("engine"), rgb=None, bundled_bay=True, positions=np.eye(3)))
    textures = SimpleNamespace(paint_uv=PAINT_TEXEL_UV)
    full = vista.replacement(plan, 4, textures)
    detail = vista.replacement(plan, 2, textures, full=full)
    builder = Builder(b"play")
    photo = SimpleNamespace(assembly="enginebay")
    sections = [SimpleNamespace(subsections=[photo])]

    def geometry(b, secs, lod, damage_field, *, vista, **kwargs):
        assert lod == 1 and damage_field is plan.ext_field and vista is detail
        assert kwargs["textures"] is textures
        assert vista.separate(secs, {id(photo): 1})
        coarse = b.add_flat(PAINT_LOD1, bytes(3 * 32), [0, 2, 1])
        vista.coarse.add(coarse.uid)
        return {pair: [coarse]}

    plan._geometry = geometry
    with patch.object(plan, "_finish", wraps=plan._finish) as finish:
        merged = plan.exterior(builder, 1, sections, vista=detail, textures=textures)
    assert finish.call_args.args[3] is plan.ext_field
    assert merged == builder.subs and len(merged) == 1
    assert merged[0].material == PAINT_LOD1 and merged[0].base_vertex == 3
    assert builder.indices == [0, 1, 2]
    buf = builder.buffers[32]
    for i in range(3, 6):
        offset = 32 * i
        assert tuple(buf[offset + 16 : offset + 18]) == pair
        np.testing.assert_array_equal(
            np.frombuffer(buf, "<f2", 4, offset + 8), np.float16((*PAINT_TEXEL_UV, *DECAL_CLEAN_UV1))
        )
        pos = np.frombuffer(buf, "<i2", 3, offset) / 4096
        np.testing.assert_array_equal(np.frombuffer(buf, "<f2", 3, offset + 24), pos + 0.25)
    assert not full.coarse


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
        fields[key] = SimpleNamespace(path=f"Game:/Media/cars/test/textures/{path}/swatches/{key}_art.swatchbin")
    params = SimpleNamespace(shader_name=shader, parameters=fields)
    return SimpleNamespace(name="unrelated_slot_name", params=params)


def _rgba_dds(pixels, fmt=fh4_emblems.RGBA8_UNORM):
    arr = np.asarray(pixels, np.uint8)
    h, w = arr.shape[:2]
    header = dds.dds_header(w, h, 1, fourcc=b"DX10") + struct.pack("<5I", fmt, 3, 0, 1, 0)
    return header + arr.tobytes()


def _channel_dds(values, *, alpha=False, fmt=fh4_emblems.RGBA8_UNORM):
    arr = np.asarray(values, np.uint8)
    rgba = np.zeros((*arr.shape, 4), np.uint8)
    rgba[:, :, 3 if alpha else 0] = arr
    return _rgba_dds(rgba, fmt=fmt)


def test_symbol_alpha_and_linear_clamp_including_static_unlit_branch():
    em = fh4_emblems
    values = {
        vista._SYMBOL_COLOUR: False,
        vista._SYMBOL_LIGHT: False,
        3877557170: (0.9, 0.1, 0.0, 1.0),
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
        # T1B: [6].z light switch at controller=0 leaves static colour unchanged.
        mat.params.parameters[vista._SYMBOL_LIGHT].value = True
        rgba_lit, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(rgba_lit, rgba)
        # T1B: [6].x colour override substitutes [0].rgb unclamped while keeping t16.a.
        mat.params.parameters[vista._SYMBOL_COLOUR].value = True
        rgba_col, _ = vista.artwork({}, mat, {})
        assert tuple(rgba_col[0, 1, :3]) == vista.reflectance((0.9, 0.1, 0.0), (0, 0.5, 0))
        np.testing.assert_array_equal(rgba_col[:, :, 3], mask)
        # Non-art library remains rejected.
        mat.params.parameters[
            em.BADGE_DIFFUSE_MAP
        ].path = "Game:/Media/cars/_library/textures/screws/swatches/x.swatchbin"
        assert vista.artwork({}, mat, {}) is None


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
    nrml = np.zeros((4, 4, 4), np.uint8)
    nrml[:, :2, 3] = 255
    with patch.object(vista.cal, "_load_dds_bytes", return_value=_rgba_dds(nrml)):
        rgba, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(rgba[0, [0, 2]], [[188, 188, 0, 255], [188, 188, 0, 0]])
    mask = _channel_dds([[255, 0]])
    with patch.object(vista.cal, "_load_dds_bytes", return_value=mask):
        values.update({vista._NDO_DIFFUSE: False, em.TILING: (1, 1), 1559741323: (1, 1, 1), 2395847380: (0, 0, 1)})
        mat = _art_material("int_ch1_normdiffuseopacity", values, {em.OPACITY: "symbols"})
        rgba, _ = vista.artwork({}, mat, {})
        assert tuple(rgba[0, 0]) == (0, 0, 255, 255)
        assert tuple(rgba[0, 1]) == (0, 0, 255, 0)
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
    diff = np.full((4, 4, 4), 128, np.uint8)
    diff[:, :2, 3] = 0
    diff[:, 2:, 3] = 255
    nrml = np.zeros((4, 4, 4), np.uint8)
    nrml[:, :2, 3] = 147
    nrml[:, 2:, 3] = 67
    blobs = {
        mat.params.parameters[em.BADGE_DIFFUSE_MAP].path: _rgba_dds(diff),
        mat.params.parameters[em.BADGE_NORMAL_MAP].path: _rgba_dds(nrml),
    }
    with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c: blobs[p]):
        rgba, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(rgba[0, [0, 2]], [[188, 188, 188, 147], [255, 255, 255, 67]])
        mat.params.parameters[em.BADGE_NORMAL_TILING].value = (2, 1)
        assert vista.artwork({}, mat, {}) is None


def test_art_attaches_across_split_modelbins_of_same_assembly_only():
    art_same = _model("engine", render_pass=0x38)
    art_other = _model("trunkbay", render_pass=0x38)
    opaque = _model("engine")
    opaque[1].materials = [SimpleNamespace(name="frame")]
    for part in (art_same, art_other):
        part[1].materials = [SimpleNamespace(name="badge", params=SimpleNamespace(shader_name="int_symbols"))]
        part[1].uvs = [[(0, 0), (1, 0), (1, 1)]]
    xyz = np.eye(3)
    tile = np.full((32, 32, 4), 255, np.uint8)
    with (
        patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))),
        patch.object(vista, "swatch", return_value=(1, 2, 3)),
        patch.object(vista, "artwork", return_value=(tile, (1, 1))) as decode,
    ):
        draws = []
        vista.collect(SimpleNamespace(ns={}), [opaque, art_same, art_other], draws)
        # T1A: sibling modelbin of "engine" attaches; "trunkbay" has no opaque draw and is rejected.
        assert decode.call_count == 1
        assert len(draws) == 2
        assert draws[0].assembly == "engine" and draws[0].tile is None
        assert draws[1].assembly == "engine" and draws[1].uv is not None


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


def test_dual_surface_uses_diffuse_alpha_gloss_red_and_tint_map():
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BASE_MAP: True,
        em.DIFFUSE_MAP: False,
        em.LERP: True,
        em.BADGE_DIFFUSE_TILING: (1, 1),
        1711498804: (1, 1),
        fh4_badge_bake.TINT_SCALE: (1, 1),
        1525282501: (0, 0, 0),
        1472405926: (0, 0, 0),
        em.COLOUR: (1, 1, 1),
        1535809763: (0, 0, 1),
        1141578547: (1, 0, 0),
    }
    paths = {em.BADGE_DIFFUSE_MAP: "symbols", em.GLOSS: "screws", fh4_badge_bake.TINT: "mfr"}
    mat = _art_material("int_ch1_dualsurface_diffuse", values, paths)
    with (
        patch.object(vista.cal, "_decode_diffuse_lin", return_value=(np.full((1, 2, 3), 0.5), np.array([[243, 1]]))),
        patch.object(vista.cal, "_load_dds_bytes", return_value=_channel_dds([[0, 255]])),
    ):
        rgba, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(rgba[0], [[0, 0, 255, 243], [255, 188, 188, 1]])
        # T2A: tint map [9].z multiplies [3] before F0 lerp.
        mat.params.parameters[em.DIFFUSE_MAP].value = True
        rgba_t, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(rgba_t[0, 0], [0, 0, 188, 243])
        mat.params.parameters[em.BASE_MAP].value = False
        assert vista.artwork({}, mat, {}) is None


def test_layered_badge_diffuse_alpha_is_weight_not_coverage():
    em = fh4_emblems
    values = {
        em.CLC_OPACITY: True,
        em.CLC_LERP: True,
        em.CLC_DIFFUSE_MAP: True,
        em.MULTIPLIER: (0.5, 0, 0),
        em.FIRST: (0, 0.5, 0),
        em.BADGE_NORMAL_TILING: (1, 1),
    }
    mat = _art_material(em.CLC, values, {em.BADGE_NORMAL_MAP: "mfr", em.BADGE_DIFFUSE_MAP: "mfr"})
    nrml = np.zeros((4, 4, 4), np.uint8)
    nrml[:, :, 3] = [0, 127, 128, 255]
    diff = np.full((4, 4, 4), 255, np.uint8)
    diff[:, :2, 3] = 0
    blobs = {
        mat.params.parameters[em.BADGE_NORMAL_MAP].path: _rgba_dds(nrml),
        mat.params.parameters[em.BADGE_DIFFUSE_MAP].path: _rgba_dds(diff),
    }
    with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c: blobs[p]):
        tile, scale = vista.artwork({}, mat, {})
        assert scale == (1, 1)
        np.testing.assert_array_equal(tile[0, :, 3], [0, 126, 129, 255])
        assert tuple(tile[0, 0, :3]) == (188, 0, 0)
        assert tuple(tile[0, 3, :3]) == vista.reflectance((0.75,) * 3, (0, 0.5, 0))
        # T1C: CLC_LERP=False is also valid on bake_badge; CLC_OPACITY=False is rejected on pass 0x38.
        mat.params.parameters[em.CLC_LERP].value = False
        tile_unlerped, _ = vista.artwork({}, mat, {})
        assert tuple(tile_unlerped[0, 0, :3]) == vista.reflectance((0.75,) * 3, (0, 0.5, 0))
        mat.params.parameters[em.CLC_LERP].value = True
        mat.params.parameters[em.CLC_OPACITY].value = False
        assert vista.artwork({}, mat, {}) is None
        mat.params.parameters[em.CLC_OPACITY].value = True
        mat.params.parameters[em.BADGE_NORMAL_TILING].value = (2, 1)
        assert vista.artwork({}, mat, {}) is None


def test_two_metal_badge_nests_the_two_red_masks():
    em = fh4_emblems
    mat = _art_material(
        fh4_badge_bake.TWO,
        {
            em.CLC_OPACITY: True,
            em.CLC_DIFFUSE_MAP: False,
            em.CLC_COLOUR: (0, 0, 0.5),
            fh4_badge_bake.METAL: (1, 0, 0),
            em.MULTIPLIER: (0, 1, 0),
            em.FIRST: (0, 0, 0),
            em.BADGE_NORMAL_TILING: (1, 1),
            em.CLC_MASK_TILING: (1, 1),
            fh4_badge_bake.SECOND_SCALE: (1, 1),
        },
        {em.BADGE_NORMAL_MAP: "mfr", em.CLC_MASK: "mfr", fh4_badge_bake.SECOND: "mfr"},
    )
    nrml = np.full((4, 4, 4), 255, np.uint8)
    m1 = np.zeros((4, 4, 4), np.uint8)
    m1[:, :, 0] = [255, 0, 255, 255]
    m2 = np.zeros((4, 4, 4), np.uint8)
    m2[:, :, 0] = [0, 255, 255, 255]
    blobs = {
        mat.params.parameters[em.BADGE_NORMAL_MAP].path: _rgba_dds(nrml),
        mat.params.parameters[em.CLC_MASK].path: _rgba_dds(m1),
        mat.params.parameters[fh4_badge_bake.SECOND].path: _rgba_dds(m2),
    }
    with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c: blobs[p]):
        tile, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(tile[0, :3], [[255, 0, 0, 255], [0, 255, 0, 255], [0, 0, 188, 255]])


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
        em.BADGE_GLOSS_TILING: (2, 1),
    }
    nrml = np.zeros((4, 4, 4), np.uint8)
    nrml[:, :2, 3] = 55
    nrml[:, 2:, 3] = 255
    gloss = np.zeros((4, 4, 4), np.uint8)
    gloss[:, 2:, 0] = 255
    for shader, expected in [
        (fh4_badge_bake.RTINT, [[188, 0, 0, 55], [0, 255, 255, 255]]),
        (fh4_badge_bake.DNU, [[255, 0, 255, 55], [0, 188, 255, 255]]),
        (fh4_badge_bake.LOCAL, [[255, 0, 0, 55], [0, 188, 0, 255]]),
    ]:
        mat = _art_material(shader, values, {em.BADGE_NORMAL_MAP: "mfr", em.GLOSS: "mfr"})
        blobs = {
            mat.params.parameters[em.BADGE_NORMAL_MAP].path: _rgba_dds(nrml),
            mat.params.parameters[em.GLOSS].path: _rgba_dds(gloss),
        }
        with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c, b=blobs: b[p]):
            tile, scale = vista.artwork({}, mat, {})
            assert scale == (2, 1)
            np.testing.assert_array_equal(tile[0, [0, 2]], expected)
        # Missing TINT parameter when DIFFUSE_MAP=True still fails closed.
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
    alpha = _channel_dds([[0, 255]], alpha=True)
    with patch.object(vista.cal, "_load_dds_bytes", return_value=alpha):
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
    with patch.object(vista.cal, "_load_dds_bytes", return_value=_channel_dds([[170]])):
        tile, scale = vista.artwork({}, mat, {})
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
    blobs = {
        mat.params.parameters[em.OPACITY].path: _channel_dds([[7, 200]]),
        mat.params.parameters[1362743256].path: _channel_dds([[0, 255]]),
    }
    with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c: blobs[p]):
        tile, _ = vista.artwork({}, mat, {})
        np.testing.assert_array_equal(tile[0], [[255, 0, 255, 7], [188, 255, 0, 200]])
    mat.params.parameters[574333161].value = (1, 2)
    with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c: blobs[p]):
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
    [(mapped, uid, page)] = vista._install_art(builder, plan, textures, [item])
    np.testing.assert_array_equal(mapped[0].uv, item.uv / 32)
    assert builder.layout[uid] == (32, 5)
    original, private, maco = drsp.children
    assert chnk.child(original, "DXTC").payload == b"source"
    blob = chnk.child(private, "DXTC").payload
    assert len(blob) == page.size and blob[84:88] == b"DXT5"
    assert chnk.child(private, "UIDC").payload == page.uid
    _, _, pixels = dds.decode_dds(blob)
    np.testing.assert_array_equal(np.frombuffer(pixels, np.uint8).reshape(tile.shape)[:, :, 3], tile[:, :, 3])
    name = PureWindowsPath(chnk.child(maco, "MATX").payload.decode().rstrip("\x00")).name
    programs = set(fx.UIDS.values())
    assert upvh._check_decal_maco(None, 0, name, maco, programs, programs) == ([], [])


def test_exterior_reuses_full_palette_and_artwork_with_exterior_materials():
    from tests.test_decals import _template
    from tests.test_lamp_shaders import _container, _leaf

    from dsfforza.convert import decal_shaders as fx
    from dsfforza.convert import dsf_materials as dm
    from dsfforza.convert import lamp_shaders as ls
    from dsfforza.formats import chnk, upvh

    def chassis(uid, path):
        diffuse = _leaf("MARP", ls.marp_tex("g_texDiffuseMap", b"original"))
        return _container("MACO", [_leaf("MAHE", uid), _leaf("MATX", path), _container("MARC", [diffuse])])

    def entry(*children):
        return _container("VEHC", [_container("MDXN", [_container("DRSP", list(children))])])

    def binding(uid):
        return SimpleNamespace(installed=dm.Installed({dm.CHASSIS: uid}, b"original", {}), _lights_template=_template())

    tile = np.full((32, 32, 4), 255, np.uint8)
    original = _container("TEXC", [_leaf("DXTC", dds.dds_file(tile, 32, 32, 1)), _leaf("UIDC", b"original")])
    pair = (2, 3)
    plan = _paint_plan(pair, host_free=True)
    plan.ext_field = SimpleNamespace(local=set(), uv1=None)
    fixed = _draw("engine")
    art = replace(fixed, rgb=None, uv=np.array([[8, 8], [8, 12], [24, 16]]), tile=tile)
    plan.car = _car(fixed, art)
    full_entry = entry(original, chassis(b"chassis0", b"Chassis.matxml"))
    ext_entry = entry()
    # This host defines the exterior template in kind 1.
    plan._entries = None, full_entry, ext_entry, entry(chassis(b"chassis2", b"Chassis_LOD1.matxml"))
    full = vista.replacement(plan, 4, binding(b"chassis0"))
    full.install(plan, Builder(b"full"), {}, binding(b"chassis0"))
    ext = vista.replacement(plan, 2, binding(b"chassis2"), full=full)
    panels = {}
    with (
        patch.object(vista, "_pages", side_effect=AssertionError),
        patch.object(vista, "_palette", side_effect=AssertionError),
    ):
        ext.install(plan, Builder(b"play"), panels, binding(b"chassis2"))
    art_maco, fixed_maco = chnk.child(chnk.child(ext_entry, "MDXN"), "DRSP").children
    assert art_maco.tag == fixed_maco.tag == "MACO"
    assert dm.material_info(None, fixed_maco)["path"] == "Chassis_LOD1.matxml"
    assert dm.material_info(None, fixed_maco)["textures"] == {full.palette.uid}
    assert dm.material_info(None, art_maco)["textures"] == {full.artwork[0][1].uid}
    programs = set(fx.UIDS.values())
    assert upvh._check_decal_maco(None, 2, "FORZA_Decal_badge.bay", art_maco, programs, programs) == ([], [])
    assert [s.material for s in panels[pair]] == [dm.material_info(None, m)["uid"] for m in (fixed_maco, art_maco)]
    assert plan.report["forzavista_exterior"]["texture_bytes"] == 0
    assert plan.report["forzavista"]["parts"] == plan.report["forzavista_exterior"]["parts"]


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
            patch.object(vista, "_install_art", return_value=[([item], uid, vista._Texture(b"artpage0", 123))]),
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
    with patch.object(vista.cal, "_load_dds_bytes", return_value=_channel_dds([[123]], alpha=True)):
        tile, scale = vista.artwork({}, mat, {})
        assert scale == (1, 2) and tuple(tile[0, 0]) == (188, 0, 255, 123)
        del mat.params.parameters[2475239088]
        assert vista.artwork({}, mat, {}) is None


def test_art_path_admits_sponsorlogos_amw_badges_and_mfr_fabric():
    for folder in ("mfr_sponsorlogos", "amw_badges", "mfr_fabric"):
        assert vista._art_path(f"Game:/Media/cars/_library/textures/{folder}/swatches/logo.swatchbin")
    for folder in ("stitches", "geometricpatterns", "screws"):
        assert not vista._art_path(f"Game:/Media/cars/_library/textures/{folder}/swatches/pattern.swatchbin")


def test_badge_bake_cutout_art_gate_and_opaque_pass_0x11():
    em = fh4_emblems
    # T1C pass 0x38: constant-diffuse badge_ch1difnormglossao with LERP=True admitted for mfr_trimlevel,
    # while stitches/diamonds are rejected by _art_path.
    values = {
        em.USE_OPACITY: True,
        em.BASE_MAP: False,
        em.DIFFUSE_MAP: False,
        em.LERP: True,
        em.BASE_COLOUR: (0, 0, 0.5),
        em.FIRST: (0, 0, 0),
        em.COLOUR: (1, 1, 1),
        em.MULTIPLIER: (0.5, 0, 0),
        em.BADGE_NORMAL_TILING: (1, 1),
        em.BADGE_GLOSS_TILING: (1, 1),
    }
    mat = _art_material(
        fh4_badge_bake.NORMAL, values, {em.BADGE_NORMAL_MAP: "mfr_trimlevel", em.GLOSS: "mfr_trimlevel"}
    )
    nrml = np.full((4, 4, 4), 200, np.uint8)
    gloss = np.zeros((4, 4, 4), np.uint8)
    gloss[:, 2:, 0] = 255
    blobs = {
        mat.params.parameters[em.BADGE_NORMAL_MAP].path: _rgba_dds(nrml),
        mat.params.parameters[em.GLOSS].path: _rgba_dds(gloss),
    }
    with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c: blobs[p]):
        rgba, scale = vista.artwork({}, mat, {})
        assert scale == (1, 1)
        assert tuple(rgba[0, 0]) == (*vista.reflectance((0, 0, 0.5), (0, 0, 0)), 200)
        assert tuple(rgba[0, 2]) == (*vista.reflectance((0, 0, 0.5), (0.5, 0, 0)), 200)
    mat_stitch = _art_material(fh4_badge_bake.NORMAL, values, {em.BADGE_NORMAL_MAP: "stitches", em.GLOSS: "stitches"})
    assert vista.artwork({}, mat_stitch, {}) is None

    # T1C pass 0x11: opaque CLC badge (CLC_OPACITY=False, CLC_DIFFUSE_MAP=True) emits alpha=255 in collect().
    clc_mat = _art_material(
        em.CLC,
        {
            em.CLC_OPACITY: False,
            em.CLC_LERP: False,
            em.CLC_DIFFUSE_MAP: True,
            em.FIRST: (0, 0, 0),
        },
        {em.BADGE_DIFFUSE_MAP: "mfr_trimlevel"},
    )
    part = _model("engine")
    part[1].materials = [clc_mat]
    part[1].uvs = [[(0.1, 0.1), (0.5, 0.1), (0.1, 0.5)]]
    diff = np.zeros((32, 32, 4), np.uint8)
    diff[:, :, 0] = 128
    xyz = np.eye(3)
    with (
        patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))),
        patch.object(vista.cal, "_load_dds_bytes", return_value=_rgba_dds(diff)),
    ):
        draws = []
        vista.collect(SimpleNamespace(ns={}), [part], draws)
        assert len(draws) == 1 and draws[0].uv is not None
        assert np.all(draws[0].tile[:, :, 3] == 255)


def test_t2a_metal_ch1_tint_map_and_lerp_on_pass_0x38():
    em = fh4_emblems
    for shader in vista._METAL_CH1:
        values = {
            em.USE_OPACITY: True,
            em.EMISSION: False,
            em.DIFFUSE_MAP: True,
            em.LERP: True,
            em.TILING: (1, 1),
            fh4_badge_bake.TINT_SCALE: (1, 1),
            em.BADGE_GLOSS_TILING: (1, 1),
            em.FIRST: (0, 0, 0.25),
            em.MULTIPLIER: (0.5, 1, 1),
        }
        if shader == "m_ch1normglossalphaemissive":
            values[em.OVERLAY] = False
        mat = _art_material(shader, values, {em.OPACITY: "symbols", fh4_badge_bake.TINT: "mfr", em.GLOSS: "mfr"})
        blobs = {
            mat.params.parameters[em.OPACITY].path: _channel_dds([[200, 200]]),
            mat.params.parameters[em.GLOSS].path: _channel_dds([[0, 255]]),
        }
        tint = np.array([[[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]]])
        with (
            patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c, b=blobs: b[p]),
            patch.object(vista.cal, "_decode_diffuse_lin", return_value=(tint, np.full((1, 2), 255, np.uint8))),
        ):
            rgba, scale = vista.artwork({}, mat, {})
            assert scale == (1, 1)
            assert tuple(rgba[0, 0]) == (*vista.reflectance((0, 0, 0), (0, 0, 0.25)), 200)
            assert tuple(rgba[0, 1]) == (*vista.reflectance((0, 0, 0), (0.5, 0, 0)), 200)
        mat.params.parameters[em.EMISSION].value = True
        assert vista.artwork({}, mat, {}) is None


def test_t2a_diff_ch1_base_map_clamp_order_and_lerp():
    em = fh4_emblems
    for shader, expected_r in (
        ("ch1diffnormglossalphaemissive", 0.375),  # clamp(1.0, 0.02, 0.75) * 0.5
        ("int_ch1diffnormglossalpha", 0.5),  # clamp(1.0 * 0.5, 0.02, 0.75)
    ):
        values = {
            em.USE_OPACITY: True,
            em.BASE_MAP: True,
            em.DIFFUSE_MAP: False,
            em.LERP: True,
            em.TILING: (1, 1),
            em.BADGE_DIFFUSE_TILING: (1, 1),
            em.BADGE_GLOSS_TILING: (1, 1),
            524203945: (0.5, 0.5, 0.5),
            em.FIRST: (0, 0, 0),
            em.COLOUR: (1, 1, 1),
            em.MULTIPLIER: (0, 0.5, 0),
        }
        paths = {em.OPACITY: "symbols", em.BADGE_DIFFUSE_MAP: "symbols", em.GLOSS: "symbols"}
        if shader == "ch1diffnormglossalphaemissive":
            values[em.OVERLAY] = False
            paths[em.EMISSION_MAP] = "globaltextures"
        mat = _art_material(shader, values, paths)
        if shader == "ch1diffnormglossalphaemissive":
            mat.params.parameters[
                em.EMISSION_MAP
            ].path = "globaltextures/swatches/flatcolor_maskonechnblack_x.swatchbin"
        blobs = {
            mat.params.parameters[em.OPACITY].path: _channel_dds([[180, 180]]),
            mat.params.parameters[em.GLOSS].path: _channel_dds([[0, 255]]),
        }
        diff = np.array([[[1.0, 0.0, 0.0], [1.0, 0.0, 0.0]]])
        with (
            patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c, b=blobs: b[p]),
            patch.object(vista.cal, "_decode_diffuse_lin", return_value=(diff, np.full((1, 2), 255, np.uint8))),
        ):
            rgba, _ = vista.artwork({}, mat, {})
            assert tuple(rgba[0, 0]) == (
                *vista.reflectance(
                    (
                        expected_r,
                        0.01 if shader.startswith("ch1") else 0.02,
                        0.01 if shader.startswith("ch1") else 0.02,
                    ),
                    (0, 0, 0),
                ),
                180,
            )
            assert tuple(rgba[0, 1]) == (
                *vista.reflectance(
                    (
                        expected_r,
                        0.01 if shader.startswith("ch1") else 0.02,
                        0.01 if shader.startswith("ch1") else 0.02,
                    ),
                    (0, 0.5, 0),
                ),
                180,
            )


def test_t2b_pass_0x11_opaque_ndo_and_diff_ch1_emit_alpha_255():
    em = fh4_emblems
    ndo = _art_material(
        "int_ch1_normdiffuseopacity",
        {
            vista._NDO_DIFFUSE: True,
            em.USE_OPACITY: False,
            em.BADGE_METAL_SWITCH: False,
            vista._NDO_TILING: (1, 1),
            707099360: (0, 0, 0),
        },
        {em.PAINT_DIFFUSE: "symbols"},
    )
    diff_mat = _art_material(
        "int_ch1diffnormglossalpha",
        {
            em.USE_OPACITY: False,
            em.BASE_MAP: True,
            em.DIFFUSE_MAP: False,
            em.LERP: False,
            em.BADGE_DIFFUSE_TILING: (1, 1),
            524203945: (1, 1, 1),
            em.COLOUR: (1, 1, 1),
            em.MULTIPLIER: (0, 0, 0),
        },
        {em.BADGE_DIFFUSE_MAP: "symbols"},
    )
    rgb = np.full((32, 32, 3), 0.5)
    alpha_zero = np.zeros((32, 32), np.uint8)
    xyz = np.eye(3)
    for mat in (ndo, diff_mat):
        part = _model("enginebay")
        part[1].materials = [mat]
        part[1].uvs = [[(0.1, 0.1), (0.5, 0.1), (0.1, 0.5)]]
        with (
            patch.object(fh4, "decode", return_value=(xyz, xyz, 0, np.arange(3))),
            patch.object(vista.cal, "_decode_diffuse_lin", return_value=(rgb, alpha_zero)),
        ):
            draws = []
            vista.collect(SimpleNamespace(ns={}), [part], draws)
            assert len(draws) == 1 and draws[0].uv is not None
            assert np.all(draws[0].tile[:, :, 3] == 255)
    # Non-art pass 0x11 texture falls back to solid swatch, not textured artwork.
    ndo.params.parameters[em.PAINT_DIFFUSE].path = "Game:/Media/cars/_library/textures/screws/swatches/x.swatchbin"
    assert vista._opaque_art({}, ndo, {}) is None


def test_srgb_opacity_mask_decodes_linear_red():
    """DXGI 99 (BC7_UNORM_SRGB) and DXGI 29 (RGBA8_UNORM_SRGB) opacity masks decode red to linear before cutout."""
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.BASE_MAP: False,
        em.DIFFUSE_MAP: False,
        em.LERP: False,
        em.TILING: (1, 1),
        em.BASE_COLOUR: (0.5, 0.5, 0.5),
        em.COLOUR: (1, 1, 1),
        em.MULTIPLIER: (0, 0, 0),
    }
    mat = _art_material("int_ch1diffnormglossalpha", values, {em.OPACITY: "symbols"})
    expected_lin = round(fh4_emblems._SRGB_TO_LINEAR[156] * 255.0)
    assert expected_lin == 85  # Below DSF's 128 cutout threshold (e.g. por_944turbo_89 att 20 mesh 6).
    # Real BC7_UNORM_SRGB (DXGI 99) vs BC7_UNORM (DXGI 98) and RGBA8_UNORM_SRGB (DXGI 29).
    for payload, expected_alpha in (
        (bc7(99, rgb=(156, 0, 0)), expected_lin),
        (bc7(98, rgb=(156, 0, 0)), 156),
        (_channel_dds(np.full((4, 4), 156, np.uint8), fmt=fh4_badge_bake._RGBA_SRGB), expected_lin),
    ):
        with patch.object(vista.cal, "_load_dds_bytes", return_value=payload):
            rgba, _ = vista.artwork({}, mat, {})
            assert int(rgba[0, 0, 3]) == expected_alpha
    # Also check _solid_sheet (int_ch1_normdiffuseopacity) honors BC7_UNORM_SRGB linear red.
    ndo = _art_material(
        "int_ch1_normdiffuseopacity",
        {
            vista._NDO_DIFFUSE: False,
            em.USE_OPACITY: True,
            em.BADGE_METAL_SWITCH: False,
            em.TILING: (1, 1),
            em.BASE_COLOUR: (0.5, 0.5, 0.5),
            707099360: (0, 0, 0),
        },
        {em.OPACITY: "symbols"},
    )
    with patch.object(vista.cal, "_load_dds_bytes", return_value=bc7(99, rgb=(156, 0, 0))):
        rgba, _ = vista.artwork({}, ndo, {})
        assert int(rgba[0, 0, 3]) == expected_lin


def test_mismatched_resolution_gloss_uses_wrapped_bilinear_sampling():
    """Mismatched gloss resolution upsamples with wrapped float bilinear taps matching DXBC, not clamped 8-bit resize."""
    em = fh4_emblems
    values = {
        em.USE_OPACITY: True,
        em.EMISSION: False,
        em.DIFFUSE_MAP: False,
        em.LERP: True,
        em.TILING: (1, 1),
        em.BADGE_GLOSS_TILING: (1, 1),
        em.FIRST: (0, 0, 0),
        em.COLOUR: (1, 1, 1),
        em.MULTIPLIER: (1, 0, 0),
    }
    mat = _art_material("int_m_ch1normglossalphaemissive", values, {em.OPACITY: "symbols", em.GLOSS: "mfr"})
    opac = np.full((8, 8), 255, np.uint8)
    gloss = np.zeros((4, 4), np.uint8)
    gloss[:, 3] = 255  # Sharp edge on the right border wraps into x=0 and x=7 on an 8-wide grid.
    blobs = {
        mat.params.parameters[em.OPACITY].path: _channel_dds(opac),
        mat.params.parameters[em.GLOSS].path: _channel_dds(gloss),
    }
    with patch.object(vista.cal, "_load_dds_bytes", side_effect=lambda _ns, p, _c: blobs[p]):
        rgba, _ = vista.artwork({}, mat, {})
    # At x=0, coord = (0.5)*(4/8) - 0.5 = -0.25 -> 0.75 * gloss[0] + 0.25 * gloss[3] = 0.25.
    # At x=7, coord = (7.5)*(4/8) - 0.5 = 3.25 -> 0.75 * gloss[3] + 0.25 * gloss[0] = 0.75.
    # Clamped Pillow resize would produce 0.0 at x=0 and 1.0 at x=7 instead.
    assert tuple(rgba[0, 0]) == (*vista.reflectance((0, 0, 0), (0.25, 0, 0)), 255)
    assert tuple(rgba[0, 7]) == (*vista.reflectance((0, 0, 0), (0.75, 0, 0)), 255)
    assert tuple(rgba[0, 5]) == (*vista.reflectance((0, 0, 0), (0.25, 0, 0)), 255)
    assert tuple(rgba[0, 6]) == (*vista.reflectance((0, 0, 0), (0.75, 0, 0)), 255)


def _mesh_entry(name, *, lod_mask, render_pass=0x11, mat_id=0, bone_index=0, skin=0):
    return SimpleNamespace(
        name=name,
        levels_of_detail=lod_mask,
        render_pass=render_pass,
        skinning_elements_count=skin,
        material_id=mat_id,
        bone_index=bone_index,
    )


def _section_with_tris(name, assembly, lod, tris_by_sub):
    from dsfforza.convert.fh4.lids import LidSection
    from dsfforza.formats import carbin

    verts = []
    subs = []
    for entry in tris_by_sub:
        mat_name, pts = entry[0], entry[1]
        lid_bind = entry[2] if len(entry) > 2 else None
        base = len(verts)
        for p in pts:
            verts.append(carbin.Vertex(position=tuple(p), normal=(0.0, 1.0, 0.0), uv0=(0.0, 0.0), uv1=(0.0, 0.0)))
        args = (mat_name, lod, 4, (0.0, 1.0, 0.0, 1.0) * 2, list(range(base, len(verts))))
        subs.append(
            LidSection(*args, lid_bind, assembly) if lid_bind is not None else vista.DrivingSection(*args, assembly)
        )
    sec = carbin.Section(name, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts if lod else [], [])
    sec.subsections = subs
    return sec


def test_separate_preserves_shared_int_gauges_and_non_lid_bone_draws():
    """#1345: keep shared LODS0 int_gauges faces and lid-bound non-lid-bone draws across rake while stripping coarse/cutouts/struts."""
    bones = [
        SimpleNamespace(name="root", parent_index=-1),
        SimpleNamespace(name="boneHood", parent_index=0),
        SimpleNamespace(name="boneTach", parent_index=1),
        SimpleNamespace(name="boneHoodStrutLowerL", parent_index=0),
        SimpleNamespace(name="root_boneHood001", parent_index=1),
        SimpleNamespace(name="boneHood001", parent_index=4),
    ]
    mats = [
        SimpleNamespace(
            name="blkPlastic_lgl", params=SimpleNamespace(shader_name="int_ch2_simple_glossvar_001", parameters={})
        ),
        SimpleNamespace(name="int_gauges", params=SimpleNamespace(shader_name="int_gauges", parameters={})),
        SimpleNamespace(name="needle_orange", params=SimpleNamespace(shader_name="ch1emissive_difnorm", parameters={})),
        SimpleNamespace(
            name="screw_001", params=SimpleNamespace(shader_name="int_ch1_normdiffuseopacity", parameters={})
        ),
    ]
    m_coarse = _mesh_entry("hoodLiner_a_LOD0", lod_mask=0x2, render_pass=0x11, mat_id=0, bone_index=1)
    m_pod = _mesh_entry("TachPod_a_LODS0", lod_mask=0x3, render_pass=0x11, mat_id=0, bone_index=1)
    m_face = _mesh_entry(
        "TachPod_a_LODS0|TachPod_label_a_LODS0", lod_mask=0x3, render_pass=0x38, mat_id=1, bone_index=1
    )
    m_needle = _mesh_entry("tach_a_LODS0", lod_mask=0x3, render_pass=0x11, mat_id=2, bone_index=2)
    m_screw = _mesh_entry("hoodLiner_label_a_LODS0", lod_mask=0x3, render_pass=0x38, mat_id=3, bone_index=1)
    m_strut = _mesh_entry("strutLowerL_a_LODS0", lod_mask=0x3, render_pass=0x11, mat_id=0, bone_index=3)
    m_subhood = _mesh_entry("hoodLinerCustom_a_LODS0", lod_mask=0x3, render_pass=0x11, mat_id=0, bone_index=5)
    model = SimpleNamespace(
        attachment=(0, r"Game:\Media\cars\amc_rebel_70\hoodliner_a.modelbin"),
        draw_groups=fh4.EXTERIOR,
        skeleton=SimpleNamespace(bones=bones),
        materials=mats,
        meshes=[m_coarse, m_pod, m_face, m_needle, m_screw, m_strut, m_subhood],
    )
    coords = {
        id(m_coarse): np.array([[0.0, 0.5, 1.0], [0.1, 0.5, 1.0], [0.0, 0.5, 1.1]]),
        id(m_pod): np.array([[0.2, 0.3, 1.4], [0.3, 0.3, 1.4], [0.2, 0.4, 1.4]]),
        id(m_face): np.array([[0.21, 0.31, 1.41], [0.29, 0.31, 1.41], [0.25, 0.35, 1.41]]),
        id(m_needle): np.array([[0.22, 0.32, 1.42], [0.28, 0.32, 1.42], [0.25, 0.36, 1.42]]),
        id(m_screw): np.array([[0.4, 0.3, 1.4], [0.41, 0.3, 1.4], [0.4, 0.31, 1.4]]),
        id(m_strut): np.array([[0.5, 0.2, 1.2], [0.51, 0.2, 1.2], [0.5, 0.3, 1.2]]),
        id(m_subhood): np.array([[-0.5, 0.45, 0.9], [-0.4, 0.45, 0.9], [-0.5, 0.55, 0.9]]),
    }

    def decode(_model, mesh):
        xyz = coords[id(mesh)].copy()
        return xyz, np.tile([0.0, 1.0, 0.0], (3, 1)), 0, np.arange(3)

    archive = object()
    lib = SimpleNamespace(ns={}, index={model.attachment[1]: (archive, "model")}, resolve=str)
    clip = _lid_clip("boneHood", "boneHoodStrutLowerL")
    draws = []
    with (
        patch.object(fh4, "decode", side_effect=decode),
        patch.object(vista, "swatch", return_value=(40, 40, 40)),
        patch.object(fh4_aero, "_read_clip", return_value=clip),
        patch.object(fh4_needles, "_scene", side_effect=ValueError("no gr2")),
    ):
        vista.collect(lib, [("Hood", model, 0x3F, 0, False)], draws)

    hood_xform = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.5, 1.0, 1.0))
    hood_bind = ("hood", "bonehood", hood_xform)
    hood_sec = _section_with_tris(
        "hooda",
        None,
        1,
        [("dsf_paint", np.array([[0.0, 0.5, 1.0], [0.5, 0.5, 1.0], [0.0, 0.5, 1.5]]), hood_bind)],
    )
    sec = _section_with_tris(
        "body",
        "hoodliner",
        1,
        [
            ("dsf_trim_art", coords[id(m_coarse)]),
            ("dsf_trim_art", coords[id(m_pod)], hood_bind),
            ("gauge_emissive", coords[id(m_face)], hood_bind),
            ("dsf_trim_art", coords[id(m_needle)], hood_bind),
            ("dsf_trim_art", coords[id(m_screw)], hood_bind),
            ("dsf_trim_art", coords[id(m_strut)]),
            # Descendant of boneHood (boneHood001 -> root_boneHood001 -> boneHood) with NO lid_bind on body:
            # must NEVER be preserved onto chassis (TVR_TuscanS_01 regression).
            ("dsf_trim_art", coords[id(m_subhood)]),
        ],
    )
    # Apply rake pitch to both body section and forzavista items in lockstep.
    fh4._apply_rake_pitch([hood_sec, sec], [], draws, {}, {}, 0.25, -0.4, 0.035)
    car = _car(*draws)
    car.body = [hood_sec, sec]
    plan = SimpleNamespace(
        car=car,
        chassis=(0, 0),
        panels={(0, 0): SimpleNamespace(part=1, role=38), (15, 17): SimpleNamespace(part=2, role=4)},
        _first=lambda roles: (15, 17) if roles == (4,) else None,
    )
    full = vista.replacement(plan, 4, object())
    assert len(full.draws) == 1 and isinstance(full.draws[0], vista.Draw)
    assert all(p.lid_bone == "bonehood" for p in full.preserved)
    exterior = vista.replacement(plan, 2, object(), full=full)
    triangles = {id(sub): (np.array([0]), sub.tri_array()) for sub in sec.subsections}
    coarse = exterior.separate([sec], triangles)

    s_coarse, s_pod, s_face, s_needle, s_screw, s_strut, s_subhood = sec.subsections
    assert set(triangles) == {id(s_face), id(s_needle)}
    assert set(coarse) == {id(s_coarse), id(s_pod), id(s_screw), id(s_strut), id(s_subhood)}
    assert not vista.without_detail(plan.car).scene.forzavista


def test_separate_preserves_coarser_lod_of_independent_non_lid_bone_only():
    """Coarser LODs of a preserved non-lid bone (e.g. LEX_ISF_09 wipers at LOD3) stay kept; LOD0-only bones stay stripped."""
    bones = [
        SimpleNamespace(name="root", parent_index=-1),
        SimpleNamespace(name="boneWiperL", parent_index=0),
        SimpleNamespace(name="boneCoarseOnly", parent_index=0),
    ]
    mats = [
        SimpleNamespace(name="blk", params=SimpleNamespace(shader_name="ch2diffnormglossalphaemissive", parameters={}))
    ]
    m_bay_s0 = _mesh_entry("engineBay_a_LODS0", lod_mask=0x3, mat_id=0, bone_index=0)
    m_bay_l3 = _mesh_entry("engineBay_a_LOD3", lod_mask=0x10, mat_id=0, bone_index=0)
    m_wiper_s0 = _mesh_entry("wiperL_a_LODS0", lod_mask=0x3, mat_id=0, bone_index=1)
    m_wiper_l3 = _mesh_entry("wiperL_a_LOD3", lod_mask=0x10, mat_id=0, bone_index=1)
    m_coarse_only = _mesh_entry("coarse_a_LOD0", lod_mask=0x2, mat_id=0, bone_index=2)
    model = SimpleNamespace(
        attachment=(0, r"Game:\Media\cars\lex_isf_09\enginebay_a.modelbin"),
        draw_groups=fh4.EXTERIOR,
        skeleton=SimpleNamespace(bones=bones),
        materials=mats,
        meshes=[m_bay_s0, m_bay_l3, m_wiper_s0, m_wiper_l3, m_coarse_only],
    )
    coords = {
        id(m_bay_s0): np.array([[0.0, 0.1, 1.0], [0.1, 0.1, 1.0], [0.0, 0.2, 1.0]]),
        id(m_bay_l3): np.array([[0.0, 0.1, 1.5], [0.1, 0.1, 1.5], [0.0, 0.2, 1.5]]),
        id(m_wiper_s0): np.array([[0.2, 0.8, 0.5], [0.6, 0.8, 0.5], [0.2, 0.82, 0.5]]),
        id(m_wiper_l3): np.array([[0.2, 0.8, 0.52], [0.6, 0.8, 0.52], [0.2, 0.82, 0.52]]),
        id(m_coarse_only): np.array([[-0.3, 0.2, 1.1], [-0.2, 0.2, 1.1], [-0.3, 0.3, 1.1]]),
    }

    def decode(_model, mesh):
        xyz = coords[id(mesh)].copy()
        return xyz, np.tile([0.0, 1.0, 0.0], (3, 1)), 0, np.arange(3)

    lib = SimpleNamespace(ns={})
    draws = []
    with (
        patch.object(fh4, "decode", side_effect=decode),
        patch.object(vista, "swatch", return_value=(30, 30, 30)),
    ):
        vista.collect(lib, [("Engine", model, 0x3F, 0, False)], draws)

    plan = SimpleNamespace(
        car=_car(*draws), chassis=(0, 0), panels={(0, 0): SimpleNamespace(part=1)}, _first=lambda _: None
    )
    full = vista.replacement(plan, 4, object())
    exterior = vista.replacement(plan, 2, object(), full=full)

    sec_l1 = _section_with_tris(
        "body",
        "enginebay",
        1,
        [
            ("dsf_trim_art", coords[id(m_bay_s0)]),
            ("dsf_trim_art", coords[id(m_wiper_s0)]),
            ("dsf_trim_art", coords[id(m_coarse_only)]),
        ],
    )
    tris_l1 = {id(s): (np.array([0]), s.tri_array()) for s in sec_l1.subsections}
    coarse_l1 = exterior.separate([sec_l1], tris_l1)
    assert set(tris_l1) == {id(sec_l1.subsections[1])}
    assert set(coarse_l1) == {id(sec_l1.subsections[0]), id(sec_l1.subsections[2])}

    sec_l3 = _section_with_tris(
        "body",
        "enginebay",
        3,
        [("dsf_trim_art", coords[id(m_bay_l3)]), ("dsf_trim_art", coords[id(m_wiper_l3)])],
    )
    tris_l3 = {id(s): (np.array([0]), s.tri_array()) for s in sec_l3.subsections}
    coarse_l3 = full.separate([sec_l3], tris_l3)
    assert set(tris_l3) == {id(sec_l3.subsections[1])}
    assert set(coarse_l3) == {id(sec_l3.subsections[0])}


def test_separate_splits_mixed_subsection_preserving_only_matching_triangles():
    p_keep = np.array([[0.1, 0.2, 0.3], [0.2, 0.2, 0.3], [0.1, 0.3, 0.3]])
    p_drop = np.array([[0.5, 0.6, 0.7], [0.6, 0.6, 0.7], [0.5, 0.7, 0.7]])
    sec = _section_with_tris("body", "hoodliner", 1, [("dsf_trim_art", np.vstack((p_keep, p_drop)))])
    sub = sec.subsections[0]
    preserved = vista._Preserved("hoodliner", p_keep, np.zeros_like(p_keep), np.array([2, 0, 1]))
    rep = vista.Replacement({"hoodliner": (15, 17)}, [], preserved=(preserved,))
    tris = {id(sub): (np.array([0, 1]), sub.tri_array())}
    coarse = rep.separate([sec], tris)
    np.testing.assert_array_equal(tris[id(sub)][0], [0])
    np.testing.assert_array_equal(coarse[id(sub)][0], [1])


def test_separate_matching_handles_half_rounding_boundary_winding_and_1um_offset():
    """Spatial-hash + 1 nm cyclic matching survives float64 rake drift at .5 boundaries while rejecting reversed or 1 um-shifted tris."""
    # Exact .5 at 10 um quantization (75003.5) with 1e-13 m float64 drift that would split rint().
    p_base = np.array(
        [[0.750035, 0.250005, -1.900005], [0.760035, 0.250005, -1.900005], [0.750035, 0.260005, -1.900005]]
    )
    p_drift = p_base.copy()
    p_drift[0, 0] -= 1e-13
    p_reversed = p_base[[0, 2, 1]]
    p_offset_1um = p_base + np.array([1e-6, 0.0, 0.0])

    sec = _section_with_tris(
        "body",
        "trunkliner",
        1,
        [
            ("dsf_trim_art", p_drift),
            ("dsf_trim_art", p_reversed),
            ("dsf_trim_art", p_offset_1um),
        ],
    )
    preserved = vista._Preserved("trunkliner", p_base, np.zeros_like(p_base), np.array([1, 2, 0]))
    rep = vista.Replacement({"trunkliner": (20, 23)}, [], preserved=(preserved,))
    tris = {id(s): (np.array([0]), s.tri_array()) for s in sec.subsections}
    coarse = rep.separate([sec], tris)
    s_drift, s_rev, s_off = sec.subsections
    assert set(tris) == {id(s_drift)}
    assert set(coarse) == {id(s_rev), id(s_off)}


def test_separate_checks_gr2_lid_ancestry_when_modelbin_parent_is_flattened():
    """GR2 parent chain (boneHood001 -> root_boneHood001 -> boneHood) blocks chassis preservation even if modelbin flattens parent to root."""
    bones = [
        SimpleNamespace(name="root", parent_index=-1),
        SimpleNamespace(name="boneHood", parent_index=0),
        SimpleNamespace(name="boneHood001", parent_index=0),  # flattened in modelbin
    ]
    gr2 = SimpleNamespace(
        name="GrannyRootBone",
        bones={
            "GrannyRootBone": SimpleNamespace(parent=None),
            "root": SimpleNamespace(parent="GrannyRootBone"),
            "root_boneHood": SimpleNamespace(parent="root"),
            "boneHood": SimpleNamespace(parent="root_boneHood"),
            "root_boneHood001": SimpleNamespace(parent="boneHood"),
            "boneHood001": SimpleNamespace(parent="root_boneHood001"),
        },
        basis=np.eye(4),
    )
    assert vista._lid_ancestor(bones, 2, gr2) == "bonehood"
    assert vista._lid_ancestor(bones, 2, None) is None


def test_separate_blocks_lid_section_with_mismatched_transform_on_chassis():
    """A LidSection whose transform misses lids.py's exact match stays on chassis (0, 0) and must NOT be preserved."""
    import math
    from collections import Counter

    from dsfforza.convert.damage.assign_map import _AssignMap

    hood_xform = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.5, 1.0, 1.0))
    bad_xform = (
        (1.0, 0.0, 0.0, 0.0),
        (0.0, 1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0, 0.0),
        (0.0, math.nextafter(0.5, 1.0), 1.0, 1.0),
    )
    hood_bind = ("hood", "bonehood", hood_xform)
    bad_bind = ("hood", "bonehood", bad_xform)
    p_face = np.array([[0.21, 0.31, 1.41], [0.29, 0.31, 1.41], [0.25, 0.35, 1.41]])
    p_needle = np.array([[0.22, 0.32, 1.42], [0.28, 0.32, 1.42], [0.25, 0.36, 1.42]])

    hood_sec = _section_with_tris(
        "hooda",
        None,
        1,
        [("dsf_paint", np.array([[0.0, 0.5, 1.0], [0.5, 0.5, 1.0], [0.0, 0.5, 1.5]]), hood_bind)],
    )
    body_sec = _section_with_tris(
        "body",
        "hoodliner",
        1,
        [
            ("gauge_emissive", p_face, hood_bind),  # exact transform -> bonnet (15, 17)
            ("dsf_trim_art", p_needle, bad_bind),  # 1-ULP mismatch -> chassis (0, 0)
        ],
    )
    s_good, s_bad = body_sec.subsections
    preserved = (
        vista._Preserved("hoodliner", p_face, np.zeros_like(p_face), np.array([0, 1, 2]), lid_bone="bonehood"),
        vista._Preserved("hoodliner", p_needle, np.zeros_like(p_needle), np.array([0, 1, 2]), lid_bone="bonehood"),
    )

    # 1. Resolved DamagePlan._assign path (as run by DamagePlan._geometry after fh4.lid_accessories):
    assign = _AssignMap()
    assign.set_sub_uniform(id(s_good), (0, 0), 1)
    assign.set_sub_uniform(id(s_bad), (0, 0), 1)
    counts = Counter({(0, 0): 2})
    reassigned = list(fh4.lid_accessories([hood_sec, body_sec], [hood_sec, body_sec], 1))
    assert reassigned == [(s_good, 4)]
    for sub, role in reassigned:
        if role == 4:
            assign.reassign_sub(sub, (15, 17), counts)

    car = SimpleNamespace(body=[hood_sec, body_sec], scene=SimpleNamespace(forzavista=[_draw("hoodliner"), *preserved]))
    plan = SimpleNamespace(
        car=car,
        chassis=(0, 0),
        panels={(0, 0): SimpleNamespace(part=1, role=38), (15, 17): SimpleNamespace(part=2, role=4)},
        _first=lambda roles: (15, 17) if roles == (4,) else None,
        _assign={(id(car.body), 1): assign},
    )
    rep = vista.replacement(plan, 2, object(), full=vista.replacement(plan, 4, object()))

    # Bonnet pass keeps s_good; chassis pass strips s_bad.
    bonnet_tris = {id(s_good): (np.array([0]), s_good.tri_array())}
    assert not rep.separate([body_sec], bonnet_tris)
    assert set(bonnet_tris) == {id(s_good)}

    chassis_tris = {id(s_bad): (np.array([0]), s_bad.tri_array())}
    coarse = rep.separate([body_sec], chassis_tris)
    assert not chassis_tris
    assert set(coarse) == {id(s_bad)}

    # 2. Fallback path without _assign still enforces exact (bone, transform) match against hooda:
    plan_no_assign = SimpleNamespace(
        car=car,
        chassis=(0, 0),
        panels=plan.panels,
        _first=plan._first,
    )
    rep_fb = vista.replacement(plan_no_assign, 2, object(), full=vista.replacement(plan_no_assign, 4, object()))
    both_tris = {id(s): (np.array([0]), s.tri_array()) for s in body_sec.subsections}
    coarse_fb = rep_fb.separate([body_sec], both_tris)
    assert set(both_tris) == {id(s_good)}
    assert set(coarse_fb) == {id(s_bad)}
