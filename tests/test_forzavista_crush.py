"""Unit tests for front Forzavista bay crush routing, outer-shell clamping, and SLOD chrome split."""

from __future__ import annotations

import struct
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from tests.test_inner_core import _closed_sedan_sections, _make_synthetic_plan, _standard_wheel_boxes

from dsfforza.convert import fh4, fh4_emblems, forza2dsf
from dsfforza.convert import fh4_forzavista as vista
from dsfforza.convert.damage import host, inner_core
from dsfforza.convert.damage.core import LAYOUT, POSITION_UNITS, Box
from dsfforza.convert.damage.plan import DamagePlan
from dsfforza.convert.dsf_common import CHROME, CHROME_LOD1, PAINT, PAINT_LOD1, Placement
from dsfforza.convert.dsf_materials import PAINT_TEXEL_UV
from dsfforza.convert.forza2dsf.builder import Builder
from dsfforza.convert.forza2dsf.car import ForzaCar, SceneInputs
from dsfforza.convert.forza2dsf.materials import CHROME_UV


def _forza_draw(assembly: str, z_forza: float, *, rgb=(40, 50, 60), chrome: bool = False) -> vista.Draw:
    # Placement(0, 0) negates X and Z: z_forza < 0 -> DSF +Z (front); z_forza > 0 -> DSF -Z (rear).
    xyz = np.array(
        [
            [-0.2, 0.4, z_forza],
            [0.2, 0.4, z_forza],
            [0.0, 0.6, z_forza - 0.1],
        ],
        dtype=np.float64,
    )
    nrm = np.tile(np.array([[0.0, 1.0, 0.0]], dtype=np.float64), (3, 1))
    return vista.Draw(assembly, xyz, nrm, np.array([0, 1, 2], dtype=np.int64), None if chrome else rgb, chrome=chrome)


def _car_with_draws(*draws) -> ForzaCar:
    return ForzaCar("test", Path(), [], [], [], scene=SceneInputs([], {}, [], forzavista=list(draws)))


def _routing_plan(draws, *, has_r37: bool = True) -> SimpleNamespace:
    pairs = {38: (0, 0), 4: (1, 2), 5: (2, 3)}
    if has_r37:
        pairs[37] = (0, 1)
    panels = {pair: SimpleNamespace(part=i + 1, role=role) for i, (role, pair) in enumerate(pairs.items())}
    return SimpleNamespace(
        car=_car_with_draws(*draws),
        chassis=(0, 0),
        panels=panels,
        place=Placement(0.0, 0.0),
        forza_box=Box((-0.95, 0.10, -2.25), (0.95, 1.35, 2.25)),
        _first=lambda roles: next((pairs[r] for r in roles if r in pairs), None),
    )


def _mat(shader: str, params: dict) -> SimpleNamespace:
    return SimpleNamespace(
        name="mat",
        params=SimpleNamespace(
            shader_name=shader,
            parameters={k: SimpleNamespace(value=v) for k, v in params.items()},
        ),
    )


class TestForzavistaCrushAndChrome(unittest.TestCase):
    def test_front_vs_rear_bay_role_routing(self) -> None:
        # Front-engine car: engine, enginebay, hoodmount in front (+Z DSF = -Z Forza) -> role 37;
        # trunkbay, trunkmount in rear (-Z DSF = +Z Forza) -> role 38.
        front_car_draws = [
            _forza_draw("engine", -1.5),
            _forza_draw("enginebay", -1.6),
            _forza_draw("hoodmount", -1.4),
            _forza_draw("trunkbay", +1.5),
            _forza_draw("trunkmount", +1.6),
            _forza_draw("hoodliner", -1.5),
            _forza_draw("trunkliner", +1.5),
        ]
        plan = _routing_plan(front_car_draws, has_r37=True)
        rep = vista.replacement(plan, 4, object())
        self.assertIsNotNone(rep)
        assert rep is not None
        self.assertEqual(rep.owners["engine"], (0, 1))
        self.assertEqual(rep.owners["enginebay"], (0, 1))
        self.assertEqual(rep.owners["hoodmount"], (0, 1))
        self.assertEqual(rep.owners["trunkbay"], (0, 0))
        self.assertEqual(rep.owners["trunkmount"], (0, 0))
        self.assertEqual(rep.owners["hoodliner"], (1, 2))
        self.assertEqual(rep.owners["trunkliner"], (2, 3))

        # Mid-engine car (FER_355Berlinetta_94 / for_gt_05): front trunkbay -> 37, rear engine/enginebay -> 38.
        mid_car_draws = [
            _forza_draw("trunkbay", -1.6),
            _forza_draw("engine", +1.4),
            _forza_draw("enginebay", +1.5),
        ]
        mid_plan = _routing_plan(mid_car_draws, has_r37=True)
        mid_rep = vista.replacement(mid_plan, 4, object())
        self.assertIsNotNone(mid_rep)
        assert mid_rep is not None
        self.assertEqual(mid_rep.owners["trunkbay"], (0, 1))
        self.assertEqual(mid_rep.owners["engine"], (0, 0))
        self.assertEqual(mid_rep.owners["enginebay"], (0, 0))

        # Fallback to chassis (38) when host has no role 37.
        no37_plan = _routing_plan(front_car_draws, has_r37=False)
        no37_rep = vista.replacement(no37_plan, 4, object())
        self.assertIsNotNone(no37_rep)
        assert no37_rep is not None
        self.assertEqual(no37_rep.owners["engine"], (0, 0))
        self.assertEqual(no37_rep.owners["enginebay"], (0, 0))

    def test_driving_engine_section_rule_majority_37_38(self) -> None:
        self.assertEqual(host.section_rule("engine"), ("majority", (37, 38)))
        self.assertEqual(host.section_rule("engineBay"), ("majority", (37, 38)))
        self.assertEqual(host.section_rule("engine_a"), ("majority", (37, 38)))

    def test_s12_outer_shell_clamp_reduces_protrusion_to_zero_and_preserves_p0(self) -> None:
        secs, roles = _closed_sedan_sections()
        wheels = _standard_wheel_boxes()
        dmg = _make_synthetic_plan(secs, roles, wheels=wheels)

        # Build a synthetic role-37 Forzavista bay submodel near the front nose (z=2.12 m, y=0.80 m)
        # whose initial s12 barely crushes (p1.z = 2.10 m) so it sticks out past the crushed outer shell.
        builder = Builder(b"\x02\x03\x04\x05")
        p0_pts = np.array(
            [
                [-0.30, 0.78, 2.12],
                [+0.30, 0.78, 2.12],
                [0.00, 0.84, 2.08],
            ],
            dtype=np.float64,
        )
        p1_unclamped = np.array(
            [
                [-0.30, 0.80, 2.10],
                [+0.30, 0.80, 2.10],
                [0.00, 0.88, 2.06],
            ],
            dtype=np.float64,
        )
        raw = bytearray(3 * 28)
        o9, o5, o12 = LAYOUT[28]
        for i in range(3):
            off = i * 28
            struct.pack_into(
                "<4h",
                raw,
                off,
                int(round(p0_pts[i, 0] * POSITION_UNITS)),
                int(round(p0_pts[i, 1] * POSITION_UNITS)),
                int(round(p0_pts[i, 2] * POSITION_UNITS)),
                int(round(0.30 * POSITION_UNITS)),
            )
            struct.pack_into("<2e", raw, off + 8, 0.5, 0.5)
            raw[off + o9 : off + o9 + 4] = bytes((0, 1, 0, 1))
            raw[off + o5 : off + o5 + 4] = bytes((128, 128, 128, 128))
            struct.pack_into("<3e", raw, off + o12, *p1_unclamped[i])

        sub = builder.add_flat(forza2dsf.TRIM, bytes(raw), [0, 1, 2])
        p0_bytes_before = [bytes(builder.buffers[28][i * 28 : i * 28 + 6]) for i in range(3)]

        env = inner_core._get_env(dmg, with_vista=True)
        assert env is not None
        shell_1 = inner_core._crushed_shell_grids(dmg, None, env, 1.0)
        yc1_full, zf1_eff, _, _ = inner_core._vista_shell_bounds_1(dmg, None, env, shell_1)
        # Confirm unclamped p1 protrudes forward past crushed front outer shell.
        zf_before = zf1_eff.sample_arr(p1_unclamped[:, 0], p1_unclamped[:, 1])
        self.assertTrue(bool((np.isfinite(zf_before) & (p1_unclamped[:, 2] > zf_before)).any()))

        res = inner_core.clamp_forzavista_crush(dmg, builder, [((0, 1), sub)], mask=4, exterior=False)
        self.assertEqual(res["subs"], 1)
        self.assertGreater(res["verts_clamped"], 0)

        # Verify p0 bytes are 100% byte-identical.
        p0_bytes_after = [bytes(builder.buffers[28][i * 28 : i * 28 + 6]) for i in range(3)]
        self.assertEqual(p0_bytes_after, p0_bytes_before)

        # Verify clamped p1 has 0.0 mm front Z and ceiling Y protrusion at f = 1.
        p1_after = np.array(
            [struct.unpack_from("<3e", builder.buffers[28], i * 28 + o12) for i in range(3)],
            dtype=np.float64,
        )
        zf_after = zf1_eff.sample_arr(p1_after[:, 0], p1_after[:, 1])
        yc_after = yc1_full.sample_arr(p1_after[:, 0], p1_after[:, 2])
        self.assertTrue(bool((~np.isfinite(zf_after) | (p1_after[:, 2] <= zf_after + 1e-3)).all()))
        self.assertTrue(bool((~np.isfinite(yc_after) | (p1_after[:, 1] <= yc_after + 1e-3)).all()))

    def test_pure_metal_slod_chrome_detection_and_install_split(self) -> None:
        # AUD_S1_15 aluminum_alpha_26 (int_ch2_simplenormalao_glossvar): pure conductor -> chrome.
        alu_alpha = _mat(
            "int_ch2_simplenormalao_glossvar",
            {
                1472405926: (0.0048, 0.0048, 0.0048, 1.0),
                2475239088: (0.9132, 0.9215, 0.9245, 1.0),
                3222774398: (1.0, 1.0, 1.0, 1.0),
            },
        )
        self.assertTrue(vista.is_pure_metal_chrome({}, alu_alpha))

        # AUD_S1_15 aluminum_clearCoat_rough_002 (int_clc_metalch2normalch1mask): pure conductor -> chrome.
        alu_clc = _mat(
            "int_clc_metalch2normalch1mask",
            {
                fh4_emblems.EMISSION: False,
                1812199748: False,
                1312426078: False,
                2475239088: (0.9132, 0.9215, 0.9245, 1.0),
                1472405926: (1.0, 1.0, 1.0, 0.0),
            },
        )
        self.assertTrue(vista.is_pure_metal_chrome({}, alu_clc))

        # White dielectric plastic (high diffuse, F0 = 0.04) -> NOT chrome.
        plastic = _mat(
            "int_ch2_simple_glossvar_001",
            {
                1940513503: (0.5776, 0.5776, 0.5776, 1.0),
                2916885314: (0.04, 0.04, 0.04, 1.0),
            },
        )
        self.assertFalse(vista.is_pure_metal_chrome({}, plastic))

        # Brass (tinted conductor: high F0 red, low F0 blue) -> stays colored, NOT achromatic chrome.
        brass = _mat(
            "int_simplediffuse",
            {
                1472405926: (0.0048, 0.0048, 0.0048, 1.0),
                2475239088: (0.625, 0.425, 0.21, 1.0),
                fh4_emblems.COLOUR: (1.0, 1.0, 1.0, 1.0),
            },
        )
        self.assertFalse(vista.is_pure_metal_chrome({}, brass))

        # Verify Replacement.install splits chrome draws to CHROME (kind 0) and CHROME_LOD1 (kind 2)
        # with CHROME_UV while keeping fixed palette and live paint intact.
        pair = (0, 1)
        plan = object.__new__(DamagePlan)
        plan.f2d = forza2dsf
        plan.car = _car_with_draws()
        plan.place = Placement(0.0, 0.0)
        plan.panels = {pair: SimpleNamespace(part=1, role=37)}
        plan.chassis = (0, 0)
        plan.swinging = set()
        plan.independent = None
        plan._host_free_mesh = True
        plan._hf_panel_boxes = {}
        plan.forza_box = Box((-1, -1, -1), (1, 1, 1))
        plan._pin_near = {}
        plan.full_field = SimpleNamespace(local=set(), uv1=None)
        plan.ext_field = plan.full_field
        plan.report = {}

        fixed = _forza_draw("enginebay", -1.5, rgb=(40, 50, 60))
        live = replace(fixed, rgb=None, chrome=False)
        chrome_d = _forza_draw("enginebay", -1.5, chrome=True)
        textures = SimpleNamespace(paint_uv=PAINT_TEXEL_UV, mul_to_refl={})

        for exterior, expected_chrome in ((False, CHROME), (True, CHROME_LOD1)):
            builder = Builder(b"chrm")
            private = b"material"
            builder.layout[private] = (28, 5)
            panels: dict[tuple, list] = {}
            detail = vista.Replacement(
                {"enginebay": pair},
                [live, fixed, chrome_d],
                exterior=exterior,
                palette=vista._Texture(b"palette0", 128) if exterior else None,
                cells={fixed.rgb: (0.5, 0.5)} if exterior else {},
            )
            with (
                patch.object(
                    vista,
                    "_palette",
                    return_value=(private, {fixed.rgb: (0.5, 0.5)}, vista._Texture(b"palette0", 128)),
                ),
                patch.object(vista, "_palette_material", return_value=private),
            ):
                detail.install(plan, builder, panels, textures)
            mats = [s.material for s in panels[pair]]
            self.assertIn(expected_chrome, mats)
            self.assertIn(PAINT if not exterior else PAINT_LOD1, mats)
            chrome_sub = next(s for s in panels[pair] if s.material == expected_chrome)
            self.assertEqual(chrome_sub.stride, 32)
            # Check UV0 == CHROME_UV on chrome vertices.
            buf32 = builder.buffers[32]
            for local_i in builder.indices[chrome_sub.first_index : chrome_sub.first_index + chrome_sub.index_count]:
                off = (chrome_sub.base_vertex + local_i) * 32
                uv = np.frombuffer(buf32, "<f2", 2, off + 8)
                np.testing.assert_array_equal(uv, np.float16(CHROME_UV))

    def test_mock_safety(self) -> None:
        mock_dmg = Mock()
        mock_builder = Mock()
        self.assertEqual(inner_core.clamp_forzavista_crush(mock_dmg, mock_builder, [], mask=4), {})
        self.assertEqual(inner_core.clamp_forzavista_crush(mock_dmg, mock_builder, [((0, 1), Mock())], mask=8), {})
        self.assertEqual(inner_core.clamp_forzavista_crush(mock_dmg, mock_builder, [((0, 1), Mock())], mask=4), {})

        # collect() integration check with mocked fh4.decode
        mesh = SimpleNamespace(
            name="enginebay_a_LODS",
            levels_of_detail=1,
            render_pass=0x11,
            skinning_elements_count=0,
            material_id=0,
            bone_index=0,
        )
        alu = _mat(
            "int_ch2_simplenormalao_glossvar",
            {
                1472405926: (0.0048, 0.0048, 0.0048, 1.0),
                2475239088: (0.913, 0.921, 0.924, 1.0),
                3222774398: (1, 1, 1, 1),
            },
        )
        model = SimpleNamespace(
            attachment=(0, r"Game:\Media\cars\x\enginebay_a.modelbin"),
            draw_groups=5,
            skeleton=SimpleNamespace(bones=[SimpleNamespace(name="root")]),
            materials=[alu],
            meshes=[mesh],
        )
        draws: list = []
        with patch.object(fh4, "decode", return_value=(np.eye(3), np.eye(3), 0, np.arange(3))):
            vista.collect(SimpleNamespace(ns={}), [("Engine", model, 1, 0, False)], draws)
        self.assertEqual(len(draws), 1)
        self.assertTrue(draws[0].chrome)
        self.assertIsNone(draws[0].rgb)
        self.assertFalse(draws[0].primary_paint)

    def test_full_lod_captures_all_vista_subs_after_coarse_removal(self) -> None:
        # Regression: vista.install() removes coarse submodels from panel_subs[pair] before
        # appending new Forzavista submodels; full_lod/exterior must track newly added subs by
        # object identity, never by list length slice, so no front bay submodel skips clamping.
        coarse_sub = SimpleNamespace(uid=b"coarse00", index_count=3)
        new_sub_a = SimpleNamespace(uid=b"vista001", index_count=6)
        new_sub_b = SimpleNamespace(uid=b"vista002", index_count=6)
        pair = (0, 1)

        class _FakeVista:
            def install(self, _dmg, _builder, panels, _textures):
                panels[pair][:] = [s for s in panels[pair] if s.uid != coarse_sub.uid]
                panels[pair].extend([new_sub_a, new_sub_b])

        captured: list[tuple[tuple[int, int], object]] = []
        excluded_seen: list[set[bytes]] = []
        plan = object.__new__(DamagePlan)
        plan.car = SimpleNamespace(body=[])
        plan.full_field = SimpleNamespace()
        plan.panels = {pair: SimpleNamespace(part=1, role=37)}
        plan.report = {"panels": {}}
        plan._geometry = lambda *_a, **_kw: {pair: [coarse_sub]}
        plan.clamp_forzavista_crush = lambda _b, added, **_kw: captured.extend(added)
        plan.append_inner_core = lambda *_a, **_kw: None
        plan.append_panel_backfaces = lambda *_a, **kw: excluded_seen.append(set(kw["exclude_sub_uids"]))
        plan._merge = lambda _b, ps: [s for subs in ps.values() for s in subs]
        plan.label = str

        part_lods: dict = {}
        plan.full_lod(SimpleNamespace(), part_lods, 4, 0, vista=_FakeVista(), textures=SimpleNamespace())
        self.assertEqual([s.uid for _, s in captured], [b"vista001", b"vista002"])
        self.assertEqual(excluded_seen, [{b"vista001", b"vista002"}])

    def test_dense_cell_step_at_small_f_respects_firewall_and_no_blowup(self) -> None:
        # Regression: a discrete 5 cm cell step into a deeper headlamp bucket at small f must
        # NOT trigger 1/f blowup behind the firewall or unbounded Z retraction.
        secs, roles = _closed_sedan_sections()
        wheels = _standard_wheel_boxes()
        dmg = _make_synthetic_plan(secs, roles, wheels=wheels)
        env = inner_core._get_env(dmg, with_vista=True)
        assert env is not None

        # Construct a synthetic dense grid with a sharp 0.35 m step in z_front_inner between
        # adjacent X cells (simulating stepping into a recessed headlamp bucket at f=0.01).
        dense = inner_core._dense_crushed_shells(dmg, None, env)
        z_arr = dense.z_front_inner.copy()
        # Pick the cell of p0 = (0.20, 0.55, 1.95) and deepen its neighbor cell by 0.35 m at slice 0..100.
        ix0 = int(np.floor((0.20 - dense.ox) / inner_core.GRID_CELL))
        iy0 = int(np.floor((0.55 - dense.oy) / inner_core.GRID_CELL))
        z_arr[:, ix0, iy0] = np.linspace(2.00, 1.75, 101)
        if ix0 + 1 < dense.nx:
            z_arr[:, ix0 + 1, iy0] = np.linspace(1.65, 1.45, 101)
        dense_step = replace(dense, z_front_inner=z_arr)

        p0 = np.array([[0.20, 0.55, 1.95], [0.249, 0.55, 1.95], [0.10, 0.55, 0.80]], dtype=np.float64)
        # Moving slightly +X pushes vertex 1 across the cell boundary into ix0+1 at f=0.01.
        p1 = np.array([[0.20, 0.55, 1.70], [0.260, 0.55, 1.70], [0.10, 0.55, 0.80]], dtype=np.float64)
        bp = np.ones(len(p0), dtype=bool)
        bn = np.ones(len(p0), dtype=bool)

        out = inner_core._tighten_vista_p1_dense(env, dense_step, p0, p1, bp, bn)
        z_fw = np.minimum(p0[:, 2], env.z_front_firewall)
        self.assertTrue(bool((out[:, 2] >= z_fw - 1e-6).all()), f"pulled behind firewall: {out[:, 2]} vs {z_fw}")
        self.assertLess(float(np.linalg.norm(out - p0, axis=1).max()), 1.5)

    def test_wheel_clearance_f16_and_mask2_cache_reuse(self) -> None:
        secs, roles = _closed_sedan_sections()
        wheels = _standard_wheel_boxes()
        dmg = _make_synthetic_plan(secs, roles, wheels=wheels)
        env = inner_core._get_env(dmg, with_vista=True)
        assert env is not None
        fw = next(w for w in env.wheels if w.hz > env.mid_z)

        # Place vertices just forward of the front wheel cylinder (including one only 2 mm outside
        # the inflated cylinder, matching FER_F12_13, and one inside the TYRE_CLAMP_PAD halo but
        # outside the raw tyre, matching ITA_Zerouno_18) whose initial p1 pulls into the tyre.
        p0_pts = np.array(
            [
                [fw.hx, fw.hy, fw.hz + fw.radius + inner_core.TYRE_CLAMP_PAD + 0.002],
                [fw.hx, fw.hy, fw.hz + fw.radius + 0.5 * inner_core.TYRE_CLAMP_PAD],
                [fw.hx * 0.5, fw.hy + 0.10, fw.hz + fw.radius + 0.18],
            ],
            dtype=np.float64,
        )
        p1_into_wheel = np.array(
            [
                [fw.hx, fw.hy, fw.hz],
                [fw.hx, fw.hy, fw.hz],
                [fw.hx * 0.5, fw.hy + 0.10, fw.hz + 0.05],
            ],
            dtype=np.float64,
        )
        o9, o5, o12 = LAYOUT[28]

        def _make_builder_sub(p1_override=None):
            b = Builder(b"\x07\x08\x09\x0a")
            raw = bytearray(3 * 28)
            p1_use = p1_into_wheel if p1_override is None else p1_override
            for i in range(3):
                off = i * 28
                struct.pack_into(
                    "<4h",
                    raw,
                    off,
                    int(round(p0_pts[i, 0] * POSITION_UNITS)),
                    int(round(p0_pts[i, 1] * POSITION_UNITS)),
                    int(round(p0_pts[i, 2] * POSITION_UNITS)),
                    int(round(0.30 * POSITION_UNITS)),
                )
                struct.pack_into("<2e", raw, off + 8, 0.5, 0.5)
                raw[off + o9 : off + o9 + 4] = bytes((0, 1, 0, 1))
                raw[off + o5 : off + o5 + 4] = bytes((128, 128, 128, 128))
                struct.pack_into("<3e", raw, off + o12, *p1_use[i])
            return b, b.add_flat(forza2dsf.TRIM, bytes(raw), [0, 1, 2])

        b4, sub4 = _make_builder_sub()
        b2, sub2 = _make_builder_sub()
        p1_partial = p1_into_wheel.copy()
        p1_partial[2, 2] += 0.05
        b2_part, sub2_part = _make_builder_sub(p1_partial)
        with patch.object(
            inner_core, "_tighten_vista_p1_dense", wraps=inner_core._tighten_vista_p1_dense
        ) as spy_tighten:
            inner_core.clamp_forzavista_crush(dmg, b4, [((0, 1), sub4)], mask=4, exterior=False)
            inner_core.clamp_forzavista_crush(dmg, b2, [((0, 1), sub2)], mask=2, exterior=True)
            # Identical mask 2 reuses mask 4's cached clamped s12 without re-running dense tightening.
            self.assertEqual(spy_tighten.call_count, 1)
            # Partial mask 2 diff only tightens the 1 differing vertex (not all 3).
            inner_core.clamp_forzavista_crush(dmg, b2_part, [((0, 1), sub2_part)], mask=2, exterior=True)
            self.assertEqual(spy_tighten.call_count, 2)
            self.assertEqual(len(spy_tighten.call_args.args[2]), 1)

        # Verify quantized float16 p1 has 0.00 mm penetration into BOTH raw and inflated cylinders.
        p1_q = np.array(
            [struct.unpack_from("<3e", b4.buffers[28], i * 28 + o12) for i in range(3)],
            dtype=np.float64,
        )
        p1_q2 = np.array(
            [struct.unpack_from("<3e", b2.buffers[28], i * 28 + o12) for i in range(3)],
            dtype=np.float64,
        )
        np.testing.assert_array_equal(p1_q, p1_q2)
        for pad in (0.0, inner_core.TYRE_CLAMP_PAD):
            rad = fw.radius + pad
            hw = fw.half_width + pad
            in0 = (np.abs(p0_pts[:, 0] - fw.hx) < hw) & (
                (p0_pts[:, 1] - fw.hy) ** 2 + (p0_pts[:, 2] - fw.hz) ** 2 < rad * rad
            )
            in_x = np.abs(p1_q[:, 0] - fw.hx) < hw
            in_r = (p1_q[:, 1] - fw.hy) ** 2 + (p1_q[:, 2] - fw.hz) ** 2 < rad * rad
            self.assertFalse(bool(((~in0) & in_x & in_r).any()), f"Wheel pen at pad={pad}: {p1_q}")

    def test_clc_metal_and_m_ch1_slod_chrome_paths(self) -> None:
        # clc_metalch2normalch1mask: pure metal (weight=1.0, neutral F0) -> chrome;
        # diffuse-dominated (weight=0.0) -> NOT chrome.
        clc_pure = _mat(
            "clc_metalch2normalch1mask",
            {
                1940513503: (0.4, 0.4, 0.4, 1.0),
                2475239088: (0.90, 0.91, 0.92, 1.0),
                2221386404: (1.0, 1.0, 1.0, 1.0),
                2263846833: 1.0,
            },
        )
        self.assertTrue(vista.is_pure_metal_chrome({}, clc_pure))
        clc_diff = _mat(
            "clc_metalch2normalch1mask",
            {
                1940513503: (0.4, 0.4, 0.4, 1.0),
                2475239088: (0.90, 0.91, 0.92, 1.0),
                2221386404: (1.0, 1.0, 1.0, 1.0),
                2263846833: 0.0,
            },
        )
        self.assertFalse(vista.is_pure_metal_chrome({}, clc_diff))

        # m_ch1normglossalphaemissive must honor DIFFUSE_MAP and LERP switches (not bypass them).
        m_ch1_lerp = _mat(
            "m_ch1normglossalphaemissive",
            {
                fh4_emblems.COLOUR: (0.9, 0.9, 0.9, 1.0),
                fh4_emblems.MULTIPLIER: (1.0, 1.0, 1.0, 1.0),
                fh4_emblems.DIFFUSE_MAP: False,
                fh4_emblems.LERP: True,
                fh4_emblems.FIRST: (0.1, 0.1, 0.1, 1.0),
                fh4_emblems.GLOSS: SimpleNamespace(path="fake_mask.swatchbin"),
            },
        )
        # Weight 0.25 lerps F0 from 0.1 to 0.9 -> 0.30 (< 0.50), so NOT chrome.
        with patch.object(vista, "_map_average", return_value=0.25):
            self.assertFalse(vista.is_pure_metal_chrome({}, m_ch1_lerp))
        # Weight 0.90 lerps F0 from 0.1 to 0.9 -> 0.82 (>= 0.50), so chrome.
        with patch.object(vista, "_map_average", return_value=0.90):
            self.assertTrue(vista.is_pure_metal_chrome({}, m_ch1_lerp))


if __name__ == "__main__":
    unittest.main()
