"""Decoded Forza race lamp/lens/cover/reflector shaders in forza_render & car_render (#371).

uv run python -m tests forza_render
"""

from __future__ import annotations

import math

import numpy as np

from dsfforza import REPO
from dsfforza.convert import lamp_shaders
from dsfforza.game import car_render as cr
from dsfforza.harness import forza_render as fr


def _quad(x0: float, x1: float, y0: float, y1: float, z: float) -> np.ndarray:
    a, b, c, d = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)
    return np.array([[a, b, c], [a, c, d]], np.float32)


def test_position_reference_keeps_the_marker_tint_and_dsf_switch():
    settings = {"slorange": {"SideLightsOrangeColor": (1.0, 0.5, 0.0, 1.0)}}
    specs = [fr.forza_lamp_spec(t, settings) for t in ("slorange", "drlwhite")]
    materials = [cr.Material("textured", None, np.ones(3), emissive=True, forza_lamp=s) for s in specs]
    # Both positions are white type 3 in the DSF plan. Only one is amber in FH1.
    rows = [(_quad(0, 1, 0, 1, 2), m, "front", np.array([[3, 8], [3, 8]])) for m in (0, 1, 0)]
    ids, lamps = fr._build_body_lamp_table(rows, materials)
    np.testing.assert_array_equal(ids, [[0, 0], [1, 1], [0, 0]])
    np.testing.assert_array_equal(cr.dsf_lamp_rgb(lamps, cr.DAY), np.zeros((2, 3)))
    lit = cr.dsf_lamp_rgb(lamps, cr.DAY_LIT)
    expected = fr.eval_forza_glow(specs[0], np.ones((1, 3)), np.ones(1), fr.FORZA_STATES["drl"])
    np.testing.assert_allclose(lit[0], expected[0] * lit[1, 0])
    np.testing.assert_allclose(lit[1], cr.dsf_lamp_rgb([cr.LampInfo(3, 8)], cr.DAY_LIT)[0])


def test_reference_tint_preserves_palette_peak_for_hdr_and_dim_markers():
    for colour in (6, 8):
        original = cr.dsf_lamp_rgb([cr.LampInfo(3, colour)], cr.DAY_LIT)[0]
        for tint in ((8.35, 2.53, 0.0), (0.21, 0.1, 0.0), (0.0, 0.0, 0.0)):
            lamp = cr.LampInfo(3, colour, reference_tint=tint)
            got = cr.dsf_lamp_rgb([lamp], cr.DAY_LIT)[0]
            expected = original.max() * np.array(tint) / max(tint) if max(tint) else np.zeros(3)
            np.testing.assert_allclose(got, expected)


def test_pwl_to_linear_matches_lamp_shaders_all_256_bytes():
    """Vectorized Xenos PWLGammaToLinear matches lamp_shaders._pwl_gamma_to_linear bit-for-bit."""
    bytes_in = np.arange(256, dtype=np.float64) / 255.0
    got = fr.pwl_to_linear(bytes_in)
    expected = np.array([lamp_shaders._pwl_gamma_to_linear(i) for i in range(256)], dtype=np.float64)
    assert np.allclose(got, expected, atol=1e-12), np.abs(got - expected).max()
    # Continuous values outside byte grid stay monotonic in [0, 1].
    cont = fr.pwl_to_linear(np.linspace(0.0, 1.0, 1001))
    assert cont[0] == 0.0 and abs(cont[-1] - 1.0) < 1e-12 and (np.diff(cont) >= -1e-12).all()


def test_srgb_to_linear_upload_unclamped_hdr():
    """Float4 ShaderSettings RGB upload matches forza-lenses-re.md §7 (unclamped HDR > 1)."""
    assert abs(fr.srgb_to_linear_upload(0.2) - 0.033104766) < 1e-6
    assert abs(fr.srgb_to_linear_upload(0.5) - 0.21404114) < 1e-6
    assert abs(fr.srgb_to_linear_upload(2.0) - 4.953846) < 1e-4
    assert abs(fr.srgb_to_linear_upload(3.6) - 19.729851) < 1e-4
    assert abs(fr.srgb_to_linear_upload(15.0) - 589.699) < 1e-2
    assert fr.srgb_to_linear_upload(0.0) == 0.0 and fr.srgb_to_linear_upload(1.0) == 1.0


def test_passive_techniques_never_emit_in_any_state():
    """Passive lenses, covers, plain glass, lights_gls_noemit, and reflectors emit zero in Forza."""
    all_on = fr.ForzaLampState(
        brake=1.0,
        reverse=1.0,
        indicator_l=1.0,
        indicator_r=1.0,
        lamps_on=1.0,
        fullbeam=1.0,
        drl=1.0,
        fog=1.0,
        ind_mode_l=1.0,
        ind_mode_r=1.0,
        sidelight=1.0,
    )
    lin_t = np.array([[0.9, 0.5, 0.2]], dtype=np.float64)
    alpha_t = np.array([1.0], dtype=np.float64)
    passive = (
        "detail_glass_clear",
        "detail_glass_red",
        "detail_glass_amber",
        "lights_glass",
        "glass",
        "glass_2",
        "red_glass",
        "lights_gls_noemit",
        "textured_reflector",
        "reflector",
        "head_light",
        "head_light2",
    )
    for fm4 in (False, True):
        for tech in passive:
            spec = fr.forza_lamp_spec(tech, fm4=fm4)
            assert not fr.is_forza_emitter(tech, fm4=fm4)
            g = fr.eval_forza_glow(spec, lin_t, alpha_t, all_on)
            assert float(np.abs(g).max()) == 0.0, (fm4, tech, g)


def test_fm4_vs_fh1_unlit_and_glow_equations():
    """FM4 uses flat ambient + RGB-masked glow; FH1 uses texel-scaled ambient + alpha-masked glow."""
    tex = np.array([[0.8, 0.2, 0.1, 0.5]], dtype=np.float64)
    lin_t = fr.pwl_to_linear(tex[:, :3])[0]
    n = np.array([[0.0, 0.0, 1.0]])
    v = np.array([[0.0, 0.0, 1.0]])
    sun = np.array([0.0, 0.0, 1.0])
    sun_c = np.array([0.9, 0.8, 0.7])
    sky = np.array([[0.3, 0.4, 0.5]])
    e2 = np.array([[0.25, 0.30, 0.35]])

    # FM4 tail_light: AmbientColor * H + L * (PaintScale * hl + CubeScale * E^2) + BrakeColor * brake * L
    spec_fm4 = fr.forza_lamp_spec("tail_light", fm4=True)
    p_fm4 = fr.eval_forza_passes(spec_fm4, tex, n, v, sun, sun_c, sky, e2, fr.FORZA_STATES["brake"])
    bc = fr.srgb_to_linear_upload(2.0)
    exp_fm4 = 0.1 * sky[0] + lin_t * (0.3 * 1.0 + 0.9 * e2[0]) + np.array([bc, 0.0, 0.0]) * lin_t
    assert np.allclose(p_fm4[0][1][0] ** 2, exp_fm4, atol=1e-6)

    # FH1 tail_light: L * (PaintScale * S * hl + AmbientColor * H + CubeScale * E^2) + BrakeColor * brake * A
    spec_fh1 = fr.forza_lamp_spec("tail_light", fm4=False)
    p_fh1 = fr.eval_forza_passes(spec_fh1, tex, n, v, sun, sun_c, sky, e2, fr.FORZA_STATES["brake"])
    exp_fh1 = lin_t * (0.3 * sun_c + 0.1 * sky[0] + 0.9 * e2[0]) + np.array([bc, 0.0, 0.0]) * 0.5
    assert np.allclose(p_fh1[0][1][0] ** 2, exp_fh1, atol=1e-6)

    # FH1 taillight2S: running uses TailLightColor (0.4), brake transitions to BrakeColor (1.5).
    spec_2s = fr.forza_lamp_spec("taillight2s", fm4=False)
    g_run = fr.eval_forza_glow(spec_2s, fr.pwl_to_linear(tex[:, :3]), tex[:, 3], fr.FORZA_STATES["running"])
    g_brk = fr.eval_forza_glow(spec_2s, fr.pwl_to_linear(tex[:, :3]), tex[:, 3], fr.FORZA_STATES["brake"])
    assert np.allclose(g_run[0], [0.2, 0.0, 0.0], atol=1e-6)
    assert np.allclose(g_brk[0], [0.75, 0.0, 0.0], atol=1e-6)


def test_forza_sqrt_compositing_and_edram_clamp():
    """detail_glass_red multiply+add and lights_glass SRCALPHA/INVSRCALPHA in sqrt(linear) + 7e3 clamp."""
    # Backing linear (4.0, 1.0, 1.0) -> sqrt (2.0, 1.0, 1.0).
    behind_enc = np.array([[2.0, 1.0, 1.0]], dtype=np.float64)
    # detail_glass_red with DarkValues=0.2, LightValues=1.0, red texel L=(0.5, 0.0, 0.0) -> filt=(0.6, 0, 0)
    spec_red = fr.forza_lamp_spec("detail_glass_red", {"detail_glass_red": {"darkvalues": 0.2, "lightvalues": 1.0}})
    n = np.array([[0.0, 0.0, 1.0]])
    v = np.array([[0.0, 0.0, 1.0]])
    sun = np.array([0.0, 0.0, 1.0])
    e2 = np.array([[0.5, 0.5, 0.5]])
    tex = np.array([[0.75, 0.0, 0.0, 0.1]], dtype=np.float64)  # alpha 0.1 must be ignored by detail_glass_red!
    passes = fr.eval_forza_passes(spec_red, tex, n, v, sun, np.ones(3), np.zeros((1, 3)), e2, fr.FORZA_STATES["off"])
    out_enc = fr.composite_forza_passes(behind_enc, passes)
    lin_r = float(fr.pwl_to_linear(np.array([0.75]))[0])
    filt_r = 0.2 + 0.8 * lin_r
    # p0 multiply: 2.0 * sqrt(filt_r); p1 add at ndv=1: e2 * Direct = 0.5 * 0.1 = 0.05
    expected_enc = np.array([2.0 * math.sqrt(filt_r) + 0.05, 0.05, 0.05])
    assert np.allclose(out_enc[0], expected_enc, atol=1e-6)

    # EDRAM 7e3 clamp: linear > 1024 clamps at enc = 32.0; negative outputs clamp to 0.0.
    huge_pass = [("opaque", np.array([[50.0, -2.0, 4.0]]), np.array([1.0]))]
    clamped = fr.composite_forza_passes(np.zeros((1, 3)), huge_pass)
    assert np.allclose(clamped[0], [32.0, 0.0, 4.0], atol=1e-12)


def test_car_render_shade_forza_multilayer_sqrt_stack():
    """End-to-end car_render rasterize + shade on opaque Forza tail behind detail_glass_red + lights_glass."""
    tail_tex = np.full((2, 2, 4), [0.8, 0.1, 0.1, 1.0], np.float32)
    lens_tex = np.full((2, 2, 4), [0.9, 0.0, 0.0, 0.2], np.float32)
    cover_tex = np.full((2, 2, 4), [0.5, 0.5, 0.5, 0.6], np.float32)

    m_tail = cr.Material(
        "textured", tail_tex, np.zeros(3, np.float32), forza_lamp=fr.forza_lamp_spec("tail_light", fm4=True)
    )
    m_lens = cr.Material(
        "lens", lens_tex, np.zeros(3, np.float32), forza_lamp=fr.forza_lamp_spec("detail_glass_red", fm4=True)
    )
    m_cov = cr.Material(
        "lens", cover_tex, np.zeros(3, np.float32), forza_lamp=fr.forza_lamp_spec("lights_glass", fm4=True)
    )

    pos = np.concatenate([_quad(-1, 1, -1, 1, 0.0), _quad(-1, 1, -1, 1, 0.1), _quad(-1, 1, -1, 1, 0.2)])
    nrm = np.concatenate([cr._face_normals(q) for q in (pos[0:2], pos[2:4], pos[4:6])])
    scene = cr.Scene(
        pos,
        nrm,
        np.zeros((6, 3, 2), np.float32),
        np.full((6, 3), 0.8, np.float32),
        np.array([0, 0, 1, 1, 2, 2], np.int32),
        [m_tail, m_lens, m_cov],
        np.zeros(6, bool),
    )
    view = cr._View(scene, cr.Camera(0.0, 0.0, 2.0), 40, 30)
    frame = cr.rasterize(scene, view, layers=4)
    assert len(frame.layers) == 2  # both lens and cover peeled

    px = 15 * 40 + 20
    c_off, a_off = cr.shade(scene, frame, cr.DAY, None, shadow=False, forza_state=fr.FORZA_STATES["off"])
    c_brk, _ = cr.shade(scene, frame, cr.DAY, None, shadow=False, forza_state=fr.FORZA_STATES["brake"])
    assert a_off[px] == 1.0
    # Red dominates both off and brake, and brake glow punches clearly through lens + cover.
    assert c_off[px, 0] > 2.0 * c_off[px, 1]
    assert c_brk[px, 0] > c_off[px, 0] + 0.15


def test_parity_with_forza_lens_emulator_when_extracted():
    """When out/re3 shaders_v16.fxobj is present, verify <= 1e-6 parity on FH1 & FM4 techniques."""
    re3 = REPO / "out" / "re3"
    if not (re3 / "fh1" / "media" / "shaders" / "cars" / "shaders_v16.fxobj").is_file():
        return
    import sys

    sys.path.insert(0, str(REPO / "tools" / "re"))
    import forza_lens as fl

    sample_techs = {
        "fh1": (
            "detail_glass_clear",
            "detail_glass_red",
            "detail_glass_amber",
            "glass",
            "lights_glass",
            "lights_gls_tail_light",
            "lights_gls_taillight2s",
            "lights_gls_indicator_left",
            "lights_gls_noemit",
            "reflector",
            "textured_reflector",
            "head_light",
            "tail_light",
            "taillightst",
            "taillight2s",
            "reverse_light",
            "indicator_left",
            "brinl",
            "lindtailside",
            "brkreverse",
            "fogred",
            "drlwhite",
            "drlwhiteswitch",
            "drlinlwhite",
            "slorange",
            "oldhead",
            "hidhead",
            "xenonhead",
            "white_brake",
        ),
        "fm4": (
            "detail_glass_clear",
            "detail_glass_red",
            "detail_glass_amber",
            "glass",
            "lights_glass",
            "reflector",
            "textured_reflector",
            "head_light",
            "tail_light",
            "tail_light_on",
            "tail_light2",
            "reverse_light",
            "white_brake",
        ),
    }
    sc = fl.Scene(
        normal=fl._norm((0.1, 0.2, 0.97)),
        eye=fl._norm((-0.2, 0.15, 0.96)),
        sun=fl._norm((0.3, 0.7, 0.6)),
        sun_colour=(0.96, 0.96, 0.96),
        sky=(0.25, 0.28, 0.32),
        env=(0.5, 0.55, 0.6),
        reflection=1.0,
        cube_dampner=0.8,
    )
    texel = (0.72, 0.31, 0.14, 0.65)
    st_fr = fr.ForzaLampState(
        brake=0.7,
        reverse=0.4,
        indicator_l=0.6,
        indicator_r=0.3,
        lamps_on=0.8,
        drl=0.9,
        fog=0.5,
        ind_mode_l=0.5,
        ind_mode_r=0.2,
        sidelight=0.85,
    )
    st_fl = {
        "dynamicLightsAmount": [st_fr.brake, st_fr.reverse, st_fr.indicator_l, st_fr.indicator_r],
        "dynamicLights2": [st_fr.lamps_on, st_fr.fullbeam, st_fr.drl, st_fr.fog],
        "dynamicLights3": [st_fr.ind_mode_l, st_fr.ind_mode_r, st_fr.sidelight, 0.0],
        "brakeReverseAmount": [st_fr.brake, st_fr.reverse, 0.0, 0.0],
    }
    for game, techs in sample_techs.items():
        fz = fl.Forza.load(game)
        for t in techs:
            emu = fz.run(t, texel, {"SpecularAmount": [0.0] * 4} | st_fl, sc)
            spec = fr.forza_lamp_spec(t, fm4=(game == "fm4"))
            got = fr.eval_forza_passes(
                spec,
                np.array([texel]),
                np.array([sc.normal]),
                np.array([sc.eye]),
                np.array(sc.sun),
                np.array(sc.sun_colour),
                np.array([sc.sky]),
                np.array([[e * e for e in sc.env]]),
                st_fr,
                reflection_scaler=sc.reflection,
                cube_dampner=sc.cube_dampner,
            )
            assert len(emu) == len(got), (game, t)
            for pa, (_, rgb_b, a_b) in zip(emu, got, strict=True):
                assert np.allclose(pa.rgb, rgb_b[0], atol=1e-5), (game, t, pa.rgb, rgb_b[0])
                assert abs(pa.alpha - float(a_b[0])) < 1e-6, (game, t, pa.alpha, float(a_b[0]))


def test_five_reference_cars_when_cached():
    """Verify exact Forza shader rendering on F50, Commodore VE, 512TR, Esprit, M3 E30 when cached."""
    cache = REPO / "out" / "cache"
    for media in ("HOL_1_CommodoreVE_11", "FER_F50_95", "FER_512TR_91", "LOT_EspritTurbo_80", "BMW_M3E30_91"):
        folder = next((cache / g / media for g in ("fh1", "fm4") if (cache / g / media).is_dir()), None)
        if folder is None:
            continue
        fs = fr.body_scene(folder, media, {"dy": 0.0, "dz": 0.0}, 1, cr.Paint.flat((120, 20, 20)), plan_lamps=False)
        pts = fs.scene.pos.reshape(-1, 3)
        lo, hi = pts.min(0), pts.max(0)
        hi[2] = lo[2] + 0.75
        view = cr._View(fs.scene, cr.Camera(168.0, 7.0, 1.6), 160, 90, box=(lo, hi))
        frame = cr.rasterize(fs.scene, view, layers=4)
        c_off, _ = cr.shade(fs.scene, frame, cr.DAY, None, shadow=False, forza_state=fr.FORZA_STATES["off"])
        c_brk, _ = cr.shade(fs.scene, frame, cr.DAY, None, shadow=False, forza_state=fr.FORZA_STATES["brake"])
        rear_reg = np.array([o.region == fr.REAR_LAMPS for o in fs.origins])
        rmask = np.zeros(160 * 90, bool)
        hit = frame.tri >= 0
        rmask[hit] = rear_reg[fs.scene.tag[frame.tri[hit]]]
        for on, gtri in reversed(frame.layers):
            rmask[on] |= rear_reg[fs.scene.tag[gtri]]
        assert rmask.sum() > 50, media
        # Commodore VE & F50 tails must be deep red unlit (not milky pink / silver, #371).
        if media in ("HOL_1_CommodoreVE_11", "FER_F50_95"):
            mean_off = c_off[rmask].mean(axis=0)
            assert mean_off[0] > 3.5 * mean_off[1], (media, mean_off)
        # All 5 cars glow cleanly on brake.
        glow_brk = np.maximum(c_brk - c_off, 0.0)[rmask].max(axis=-1)
        assert float(np.percentile(glow_brk, 95)) > 0.15, (media, float(np.percentile(glow_brk, 95)))
