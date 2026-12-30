"""FH4 CarLightScenario base inputs and driving atlas allocation."""

from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np

from dsfforza.convert import fh4
from dsfforza.convert import fh4_emblems as em
from dsfforza.convert import fh4_forzavista as vista
from dsfforza.convert.fh4 import sheets


def _material(shader, values, paths=None, name="part"):
    fields = {key: Obj(value=value) for key, value in values.items()}
    fields.update({key: Obj(path=path) for key, path in (paths or {}).items()})
    return Obj(name=name, params=Obj(shader_name=shader, parameters=fields))


def test_metal_and_fabric_driving_and_showroom_swatches():
    for shader in (
        "ext_simplemetal",
        "m_ch2normglossalphaemissive",
        "int_m_ch1normglossalphaemissive",
        "int_m_ch2normglossalphaemissive",
        "int_ch2_dualmetal_rtintmap",
    ):
        scale = 2475239088 if shader == "ext_simplemetal" else em.MULTIPLIER
        mat = _material(shader, {em.COLOUR: (1, 0.5, 0), scale: (0.04, 1, 1)})
        assert fh4.swatch({}, mat) == (56, 188, 0)
        assert vista.swatch({}, mat) == (56, 188, 0)
        del mat.params.parameters[scale]
        assert vista.surface_swatch({}, mat) is None
    for shader in ("fabric_alcantara", "fabric_suede_custom"):
        mat = _material(shader, {520862240: (0.006995411, 0.006995411, 0.006995411)})
        assert fh4.swatch({}, mat) == vista.swatch({}, mat) == (20, 20, 20)


def test_mapped_metal_switches_and_missing_gloss():
    for shader, tint, blend in (
        ("int_m_ch1normglossalphaemissive", em.DIFFUSE_MAP, em.LERP),
        ("int_ch2_dualmetal_rtintmap", em.CH2_DIFFUSE, em.CH2_LERP),
        ("int_m_ch2normglossalphaemissive", em.CH2_DIFFUSE, em.CH2_LERP),
        ("m_ch2normglossalphaemissive", em.CH2_DIFFUSE, em.CH2_LERP),
    ):
        mat = _material(
            shader,
            {tint: True, blend: True, em.FIRST: (1, 0, 0), em.COLOUR: (0, 0, 1), em.MULTIPLIER: (1, 0.5, 1)},
            {1284940182: "tint", em.GLOSS: "mask"},
        )
        with (
            patch.object(vista.cal, "_mean_texture_lin", return_value=(0, 1, 0)),
            patch.object(vista.cal, "_mean_mask", return_value=0.5) as mask,
        ):
            assert fh4.swatch({}, mat) == (188, 137, 0)
            mask.return_value = None
            assert vista.surface_swatch({}, mat) is None


def test_active_ch1_lamp_retains_emission_input():
    mat = _material(
        "int_m_ch1normglossalphaemissive",
        {em.COLOUR: (1, 0, 0), em.MULTIPLIER: (1, 1, 1), em.EMISSION: True, 3272132913: (0, 1, 0)},
    )
    assert vista.surface_swatch({}, mat) is None
    assert vista.swatch({}, mat) == (255, 0, 0)
    mat.params.parameters[em.EMISSION].value = False
    assert vista.surface_swatch({}, mat) == (255, 0, 0)


def test_group_paint_requires_the_active_constant_branch():
    keys = Obj(
        UniqueBaseColorSwitchBool=1,
        ColorGroupSwitchBool=2,
        CH1DiffuseTextureSwitchBool=3,
        UniqueBaseColorColorParam=4,
        PaintColorGroupColorParam=5,
        PaintColorColorParam=6,
        DiffuseColorAColorParam=7,
        ColorColorParam=8,
        ColorGroupColorParam=9,
        DiffuseColorGroupColorParam=10,
        DiffuseColorColorParam=11,
    )
    ns = {"ShaderParameterName": keys}
    mat = _material("carpaint_standard", {1: False, 2: True, 3: False, 4: (1, 0, 0), 5: (0, 1, 0)})
    assert fh4.swatch(ns, mat) == (0, 255, 0)
    # With UniqueBaseColorSwitchBool=True, UniqueBaseColorColorParam IS active.
    mat.params.parameters[1].value = True
    assert fh4.swatch(ns, mat) == (255, 0, 0)
    mat.params.parameters[1].value = False
    # With CH1DiffuseTextureSwitchBool=True and UniqueBaseColorSwitchBool=False,
    # disabled UniqueBaseColorColorParam is never used; fallback keeps group/paint colour.
    mat.params.parameters[3].value = True
    assert fh4.swatch(ns, mat) == (0, 255, 0)
    mat.params.parameters[3].value = False
    # With ColorGroupSwitchBool=False and UniqueBaseColorSwitchBool=False,
    # PaintColorColorParam is selected and disabled UniqueBaseColorColorParam is never used.
    mat.params.parameters[2].value = False
    assert fh4.swatch(ns, mat) is None
    mat.params.parameters[6] = Obj(value=(0, 0, 1))
    assert fh4.swatch(ns, mat) == (0, 0, 255)
    mat.params.parameters[2].value = True
    mat.wheel_paint = (0, 0, 1)
    assert fh4.swatch(ns, mat) == (0, 0, 255)


def _part(mat):
    mesh = Obj(
        name="engineBay_a_LOD0",
        material_id=0,
        levels_of_detail=2,
        render_pass=0x11,
        vertex_layout_id=0,
        uv_transforms=[((-0.25, 1.5), (0, 1))],
    )
    model = Obj(
        materials=[mat],
        meshes=[mesh],
        draw_groups=3,
        uvs=[[(-0.25, 0.75), (1.25, 0.25)]],
        vertex_layouts=[Obj(elements={"TEXCOORD0": Obj(format=35)})],
    )
    return "Dash", model, 2


def _source():
    rgb = np.zeros((4, 4, 3))
    rgb[:, -1, 0] = 1
    return rgb, np.full((4, 4), 91, np.uint8)


def test_engine_photo_periodic_window_with_occupied_art():
    mat = _material(
        "int_ch1diffusemap",
        {
            4135425886: (2, 1),
            2475239088: (0, 0, 0),
            em.BADGE_METAL_SWITCH: False,
            em.USE_OPACITY: False,
        },
        {82358208: "genericengines/swatches/long_v6_fi_diff"},
    )
    part = _part(mat)
    atlas = fh4.Sheets({})
    with patch.object(vista.cal, "_decode_diffuse_lin", side_effect=lambda *_: _source()):
        atlas.plan([part], set())
    uv = np.array(atlas.uv(mat, part[1], 0, 2)) * fh4.SIZE
    assert np.array_equal(uv[1] - uv[0], (12, 2))
    window, pos = atlas.surfaces[id(mat)]
    x, y = -np.array(window.origin)
    tile = atlas.images[pos]
    assert tile.getpixel((x - 1, y)) == tile.getpixel((x + 3, y)) == (225, 39, 39, 255)
    assert tile.getpixel((x, y)) == (39, 39, 39, 255)
    assert not atlas.unresolved
    assert fh4.role("Platform", "enginebay", mat, sheets=atlas) == "dsf_trim_art"
    cells = sheets._surface_cells(fh4.ART, 5)
    canvas = np.zeros((fh4.SIZE, fh4.SIZE), bool)
    for x, y, w, h in cells:
        assert x >= 768 and x + w <= 1280 and y >= 1664 and y + h <= 1792
        assert not canvas[y : y + h, x : x + w].any()
        canvas[y : y + h, x : x + w] = True


def test_symbols_group_by_active_rgb_keep_coverage_and_gauges():
    values = {1972415244: (1, 1), 623365166: False, 3154614827: True, em.MULTIPLIER: (0, 0, 0)}
    paths = {fh4.DIFFUSE: "buttons"}
    mat = _material("int_symbols", values, paths, "int_emissive|dashstructurebezels_a")
    duplicate = _material("int_symbols", values, paths, "int_symbolscustom_001")
    red = _material("int_symbols", values | {623365166: True, 3877557170: (1, 0, 0)}, paths, "INT_symbols_emissive_red")
    gauge = _material("int_symbols", values, paths, "gayge_001")
    legacy = _material("int_symbols", values, paths, "symbols")
    atlas = fh4.Sheets({})
    with patch.object(vista.cal, "_decode_diffuse_lin", side_effect=lambda *_: _source()):
        atlas.plan([_part(m) for m in (mat, duplicate, red, gauge, legacy)], set())
    assert atlas.counts["symbols"] == atlas.counts["gayge_001"] == 1
    assert id(gauge) not in atlas.surfaces and id(legacy) not in atlas.surfaces
    assert atlas.surfaces[id(mat)] == atlas.surfaces[id(duplicate)]
    assert fh4.role("Dash", "dash", mat, sheets=atlas) == "cockpit_badge"
    assert fh4.role("Dash", "dash", gauge, sheets=atlas) == "gauge_emissive"
    assert fh4.role("Dash", "dash", _material("int_symbols", values)) == "interior"
    for material, expected in ((mat, (39, 39, 39, 91)), (red, (255, 0, 0, 91))):
        window, pos = atlas.surfaces[id(material)]
        assert pos[1] >= 1024 and pos[0] >= 768
        assert atlas.images[pos].getpixel(tuple(-np.array(window.origin))) == expected


def test_shared_engine_photo_is_textured_in_full_entry_too():
    mat = _material(
        "int_ch1diffusemap",
        {4135425886: (1, 1), 2475239088: (0, 0, 0), em.BADGE_METAL_SWITCH: False, em.USE_OPACITY: False},
        {82358208: "engine"},
        name="frame|enginebay_a",
    )
    _, model, _ = _part(mat)
    mesh = model.meshes[0]
    geometry = (np.ones((2, 3)), np.ones((2, 3)), 0, np.array([0, 1, 0]))
    draws = []
    with (
        patch.object(vista, "candidates", side_effect=[[("engine", model, mesh)], []]),
        patch.object(fh4, "decode", return_value=geometry),
        patch.object(vista.cal, "_decode_diffuse_lin", side_effect=lambda *_: _source()),
    ):
        vista.collect(Obj(ns={}), [], draws)
    assert len(draws) == 1 and draws[0].bundled_bay and draws[0].uv is not None
    assert np.all(draws[0].tile[:, :, 3] == 255)


def test_undercarriage_uses_raw_colour_for_f0_and_clamped_diffuse():
    mat = _material(
        "undercarriage",
        {
            em.FIRST: (0, 0, 0),
            em.MULTIPLIER: (1, 1, 1),
            3118343840: 0,
            1391041955: 1,
        },
        {fh4.DIFFUSE: "base", em.GLOSS: "gloss"},
    )
    mask = np.zeros((4, 4), np.uint8)
    mask[:, -1] = 255
    with (
        patch.object(vista.cal, "_decode_diffuse_lin", return_value=_source()),
        patch.object(vista.cal, "_decode_mask_channel", return_value=mask),
    ):
        rgba, scale = vista.driving_sheet({}, mat, {})
    assert scale == (1, 1)
    assert tuple(rgba[0, 0]) == (39, 39, 39, 255)
    assert tuple(rgba[0, -1]) == (*vista.reflectance((0.8, 0.02, 0.02), (0.04,) * 3), 255)


def test_undercarriage_overflow_keeps_bounded_draws_and_averages_in_linear_light():
    mat = _material(
        "undercarriage",
        {em.FIRST: (0, 0, 0), em.MULTIPLIER: (1, 1, 1), 3118343840: 0, 1391041955: 1},
        {fh4.DIFFUSE: "base", em.GLOSS: "gloss"},
    )
    regular, huge = _part(mat), _part(mat)
    huge[1].meshes[0].uv_transforms = [((0, 6980), (0, 1))]
    huge[1].uvs = [[(0, 0), (6980, 1)]]
    rgba = np.zeros((4, 4, 4), np.uint8)
    rgba[:, :2, 0] = 255
    rgba[:, :, 3] = 255
    for parts in ([huge], [regular, huge]):
        atlas = fh4.Sheets({})
        with patch.object(vista, "driving_sheet", return_value=(rgba, (1, 1))):
            atlas.plan(parts, set())
        assert atlas.uv(mat, huge[1], 0, 2) == atlas.solid((188, 0, 0), 2)
        if regular in parts:
            a, b = atlas.uv(mat, regular[1], 0, 2)
            assert a != b
        assert not atlas.unresolved
