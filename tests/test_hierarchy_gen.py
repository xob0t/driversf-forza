"""Tests for the host-free UPVH hierarchy generator (hierarchy_gen.py)."""

from __future__ import annotations

import dataclasses
import hashlib
import math
import struct
import unittest
from pathlib import Path

import numpy as np

from dsfforza import REPO
from dsfforza.convert.damage import hierarchy_gen as hg
from dsfforza.convert.damage.core import Box
from dsfforza.formats import upvh
from dsfforza.formats.upvh_writer import Tree


def _synthetic_layout(
    *,
    doors: int = 2,
    open_top: bool = False,
    mirror_parents: dict[int, int] | None = None,
    has_bonnet: bool = True,
    has_boot: bool = True,
    has_spoiler: bool = False,
    has_bumpers: bool = True,
    has_exhaust_parts: bool = True,
    split_rear_wheel: bool = False,
    lights: list[hg.LightSpec] | None = None,
) -> hg.CarLayout:
    body_box = Box((-0.92, -0.45, -2.20), (0.92, 0.72, 2.25))
    panels: dict[int, Box] = {
        38: body_box,
        37: Box((-0.88, -0.40, 0.80), (0.88, 0.55, 2.25)),
        31: Box((0.75, -0.20, -0.35), (0.92, 0.55, 0.75)),
        32: Box((-0.92, -0.20, -0.35), (-0.75, 0.55, 0.75)),
        33: Box((0.72, -0.25, 0.75), (0.92, 0.45, 1.95)),
        34: Box((-0.92, -0.25, 0.75), (-0.72, 0.45, 1.95)),
        50: Box((0.55, 0.05, 1.85), (0.85, 0.28, 2.20)),
        51: Box((-0.85, 0.05, 1.85), (-0.55, 0.28, 2.20)),
        40: Box((0.88, 0.22, 0.45), (1.06, 0.36, 0.62)),
        41: Box((-1.06, 0.22, 0.45), (-0.88, 0.36, 0.62)),
    }
    if doors >= 4:
        panels[54] = Box((0.75, -0.20, -1.30), (0.92, 0.55, -0.35))
        panels[55] = Box((-0.92, -0.20, -1.30), (-0.75, 0.55, -0.35))
    if has_bonnet:
        panels[4] = Box((-0.75, 0.25, 0.85), (0.75, 0.55, 2.15))
    if has_boot:
        panels[5] = Box((-0.68, 0.25, -2.10), (0.68, 0.62, -1.35))
    if has_spoiler:
        panels[124] = Box((-0.70, 0.60, -2.12), (0.70, 0.74, -1.85))
    if has_bumpers:
        panels[35] = Box((-0.90, -0.42, 1.85), (0.90, 0.05, 2.25))
        panels[36] = Box((-0.90, -0.42, -2.20), (0.90, 0.12, -1.75))
    if has_exhaust_parts:
        panels[15] = Box((0.35, -0.40, -2.18), (0.60, -0.25, -1.80))
        panels[136] = Box((-0.60, -0.40, -2.18), (-0.35, -0.25, -1.80))

    mp = mirror_parents if mirror_parents is not None else {40: 31, 41: 32}
    windscreen = (Box((-0.70, 0.35, 0.35), (0.70, 0.72, 0.95)), (0.0, 0.54, 0.65), (0.86, 0.0, 0.0, 0.51))
    rear_glass = (
        None
        if open_top
        else (Box((-0.65, 0.38, -1.45), (0.65, 0.70, -0.90)), (0.0, 0.55, -1.18), (0.50, 0.0, 0.0, 0.866))
    )
    return hg.CarLayout(
        body_box=body_box,
        body_class="convertible" if open_top else ("sedan" if doors == 4 else "coupe"),
        doors=doors,
        open_top=open_top,
        wheel_hubs={
            27: (0.78, -0.36, 1.38),
            28: (-0.78, -0.36, 1.38),
            29: (0.80, -0.36, -1.32),
            30: (-0.80, -0.36, -1.32),
        },
        front_tyre=(0.33, 0.24),
        rear_tyre=(0.35, 0.29) if split_rear_wheel else (0.33, 0.24),
        split_rear_wheel=split_rear_wheel,
        panels=panels,
        mirror_parents=mp,
        windscreen=windscreen,
        rear_glass=rear_glass,
        door_glass_markers={65: (0.78, 0.30, 0.20), 67: (-0.78, 0.30, 0.20)},
        gauges=[
            hg.GaugeSpec(2, (0.42, 0.22, 0.72), sweep=95),
            hg.GaugeSpec(1, (0.36, 0.22, 0.72), sweep=137),
        ],
        exhausts=[
            hg.ExhaustSpec((-0.48, -0.33, -2.18), (0.0, 0.0, 0.0, 1.0), -1 if has_exhaust_parts else None),
            hg.ExhaustSpec((0.48, -0.33, -2.18), (0.0, 0.0, 0.0, 1.0), 1 if has_exhaust_parts else None),
        ],
        lights=lights or [],
    )


class SyntheticHierarchyGen(unittest.TestCase):
    def test_coupe_and_sedan_layouts_pass_all_invariants(self):
        for name, kwargs in (
            ("2d_coupe", {"doors": 2}),
            ("4d_sedan", {"doors": 4}),
            ("open_top", {"doors": 2, "open_top": True, "has_bumpers": False}),
            ("spoiler_split_wheels", {"doors": 2, "has_spoiler": True, "split_rear_wheel": True}),
            ("chassis_mirrors", {"doors": 2, "mirror_parents": {40: 38, 41: 38}}),
            ("wing_mirrors", {"doors": 2, "mirror_parents": {40: 33, 41: 34}}),
            ("bonnet_mirrors", {"doors": 2, "mirror_parents": {40: 4, 41: 4}}),
        ):
            with self.subTest(name=name):
                layout = _synthetic_layout(**kwargs)
                gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"test")
                fm = hg.build_modl_skeleton(gen, kind=0)
                im = hg.build_modl_skeleton(gen, kind=1)
                em = hg.build_modl_skeleton(gen, kind=2)
                self.assertEqual(
                    hg.validate_invariants(gen.upvh, full_modl=fm, int_modl=im, ext_modl=em, strict_modl=True),
                    [],
                )
                self.assertEqual(Tree.decode(gen.upvh).encode(derive_flags=True), gen.upvh)
                h = upvh.parse(gen.upvh)
                self.assertEqual(h.hierarchy_id, 304)
                # Unread donor markers 69-76 and 92 are never emitted.
                marker_roles = {r.role for r in h.records if r.type == 3}
                self.assertEqual(marker_roles & hg.UNREAD_MARKER_ROLES, set())
                # Door count matches layout exactly.
                part_roles = {r.role for r in h.records if r.type == 1}
                self.assertEqual(54 in part_roles, kwargs.get("doors", 2) >= 4)
                self.assertEqual(55 in part_roles, kwargs.get("doors", 2) >= 4)
                # Zero dead kind-0 MODL parts: every full MODL UID is referenced by UPVH.
                ref_uids = {r.uid for r in h.records if r.uid is not None}
                self.assertEqual(set(upvh.modl_part_uids(fm)), ref_uids)

    def test_mirrors_mount_directly_under_resolved_parent(self):
        for expected_parent in (31, 33, 4, 38):
            partner = {31: 32, 33: 34, 4: 4, 38: 38}[expected_parent]
            layout = _synthetic_layout(mirror_parents={40: expected_parent, 41: partner})
            gen = hg.generate_hierarchy(layout, spool_id=310, uid_prefix=b"mirr")
            h = upvh.parse(gen.upvh)
            par = upvh.parents(h)
            by_role = {r.role: r for r in h.records if r.type == 1}
            self.assertEqual(h.records[par[by_role[40].index]].role, expected_parent)
            self.assertEqual(h.records[par[by_role[41].index]].role, partner)
            # Wing-mirror spring bit (+0x10 bit 2) is synced automatically.
            self.assertTrue(upvh.read_record_flags(by_role[40].raw) & upvh.FLAG_HAS_MIRROR)
            self.assertTrue(upvh.read_record_flags(by_role[41].raw) & upvh.FLAG_HAS_MIRROR)

    def test_lights_inserted_first_under_parent_and_masks_set(self):
        lights = [
            hg.LightSpec(50, (0.7, 0.15, 2.15), (0.0, 0.0, 1.0), 0, 0x01010000),
            hg.LightSpec(51, (-0.7, 0.15, 2.15), (0.0, 0.0, 1.0), 1, 0x01010000),
            hg.LightSpec(38, (0.65, 0.25, -2.15), (0.0, 0.0, -1.0), 2, 0x18020000),
            hg.LightSpec(5, (-0.65, 0.25, -2.15), (0.0, 0.0, -1.0), 3, 0x18020000),
        ]
        layout = _synthetic_layout(lights=lights)
        gen = hg.generate_hierarchy(layout, spool_id=320, uid_prefix=b"lght")
        self.assertEqual(hg.validate_invariants(gen.upvh), [])
        h = upvh.parse(gen.upvh)
        self.assertEqual(h.counts["lights"], 4)
        # Ancestors of type-17 leaves carry bit 16 (+0x0E bit 0) automatically via derive_flags=True.
        by_role = {r.role: r for r in h.records if r.type == 1}
        for role in (38, 37, 50, 51, 5):
            self.assertTrue(upvh.read_subtree_mask(by_role[role].raw) & (1 << 16))
        self.assertFalse(upvh.read_subtree_mask(by_role[4].raw) & (1 << 16))

    def test_panel_override_plugs_derived_pdl_mass_and_hinge(self):
        custom_pdl = hg.make_box_pdl((0.40, 0.20, 0.30))
        override = hg.PanelOverride(
            pdl_model=custom_pdl,
            mass=12.5,
            hinge_pivot=(0.0, 0.50, 1.00),
            hinge_axis=(-1.0, 0.0, 0.0),
            hinge_limit=0.75,
            hinge_param=30.0,
        )
        layout = _synthetic_layout()
        gen = hg.generate_hierarchy(layout, spool_id=330, uid_prefix=b"ovrd", overrides={4: override})
        self.assertEqual(hg.validate_invariants(gen.upvh), [])
        h = upvh.parse(gen.upvh)
        bonnet = next(r for r in h.records if r.type == 1 and r.role == 4)
        hg_row = h.table("hinges")[bonnet.hinge]
        self.assertEqual(struct.unpack_from("<3f", hg_row, 0), (0.0, 0.5, 1.0))
        self.assertEqual(struct.unpack_from("<2f", hg_row, 32), (0.75, 30.0))
        bd_row = h.table("bodies")[bonnet.body]
        self.assertEqual(struct.unpack_from("<f", bd_row, 0x4C)[0], 12.5)
        at = h.pdl_offset + 0x10 + bonnet.collision
        self.assertEqual(gen.upvh[at : at + len(custom_pdl)], custom_pdl)

    def test_wheel_cylinder_inertia_and_pdl_radius(self):
        pdl = hg.make_cylinder_pdl(0.331933, 0.252186)
        rad = struct.unpack_from("<f", pdl, 8)[0]
        self.assertAlmostEqual(rad, math.sqrt(0.126093**2 + 2.0 * 0.331933**2), places=5)
        ix, iy, iz = hg.wheel_cylinder_inertia(5.0, 0.331933, 0.252186)
        self.assertAlmostEqual(ix, 0.27545, places=4)
        self.assertAlmostEqual(iy, 0.16422, places=4)
        self.assertEqual(iy, iz)

    def test_shared_rear_wheel_uses_front_tyre_even_when_rear_tyre_differs(self):
        base = _synthetic_layout(split_rear_wheel=False)
        # Deliberately pass a mismatched rear_tyre while split_rear_wheel=False.
        layout = hg.CarLayout(**{**base.__dict__, "front_tyre": (0.31, 0.22), "rear_tyre": (0.36, 0.30)})
        gen = hg.generate_hierarchy(layout, spool_id=340, uid_prefix=b"shrw")
        self.assertEqual(hg.validate_invariants(gen.upvh), [])
        h = upvh.parse(gen.upvh)
        bodies = h.table("bodies")
        by_role = {r.role: r for r in h.records if r.type == 2}
        # Front and rear share the same wheel MODL UID, cylinder PDL, and inertia.
        self.assertEqual(by_role[27].uid, by_role[29].uid)
        f_pdl = gen.upvh[
            h.pdl_offset + 0x10 + by_role[27].collision : h.pdl_offset + 0x10 + by_role[27].collision + 112
        ]
        r_pdl = gen.upvh[
            h.pdl_offset + 0x10 + by_role[29].collision : h.pdl_offset + 0x10 + by_role[29].collision + 112
        ]
        self.assertEqual(f_pdl, r_pdl)
        f_iner = struct.unpack_from("<3f", bodies[by_role[27].body], 0x40)
        r_iner = struct.unpack_from("<3f", bodies[by_role[29].body], 0x40)
        self.assertEqual(f_iner, r_iner)

    def test_fallback_aabb_panel_and_tilted_points_obb(self):
        layout = _synthetic_layout()
        gen = hg.generate_hierarchy(layout, spool_id=341, uid_prefix=b"aabb")
        h = upvh.parse(gen.upvh)
        bodies = h.table("bodies")
        for role in (4, 5):
            rec = next(r for r in h.records if r.type == 1 and r.role == role)
            rot = struct.unpack_from("<12f", bodies[rec.body], 0)
            self.assertEqual(rot, hg._IDENT_3X4)
            box = layout.panels[role]
            want_r = math.sqrt(sum((s * 0.5) ** 2 for s in box.size))
            got_r = struct.unpack_from("<f", gen.upvh, h.pdl_offset + 0x10 + rec.collision + 8)[0]
            self.assertAlmostEqual(got_r, want_r, places=5)
            # Mass follows PR #1110's max(5.0, 20.0 * V) rule and hinge follows hinge_defaults.
            vol = box.size[0] * box.size[1] * box.size[2]
            self.assertAlmostEqual(struct.unpack_from("<f", bodies[rec.body], 0x4C)[0], max(5.0, 20.0 * vol), places=4)
            lim, par = struct.unpack_from("<2f", h.table("hinges")[rec.hinge], 0x20)
            want_lim, want_par = hg.hinge_defaults(role)
            self.assertAlmostEqual(lim, want_lim, places=5)
            self.assertAlmostEqual(par, want_par, places=5)

        # Sloped bonnet points -> pure-X tilted OBB via tree.panel_box_from_points.
        xs = np.linspace(-0.7, 0.7, 8)
        zs = np.linspace(0.9, 2.1, 8)
        gx, gz = np.meshgrid(xs, zs)
        # Slope down toward +z by ~14 deg.
        gy = 0.55 - 0.25 * (gz - 0.9)
        pts = np.stack([gx.ravel(), gy.ravel(), gz.ravel()], axis=1)
        layout_pts = dataclasses.replace(layout, panel_points={4: pts})
        gen_pts = hg.generate_hierarchy(layout_pts, spool_id=342, uid_prefix=b"tilt")
        self.assertEqual(hg.validate_invariants(gen_pts.upvh), [])
        h_pts = upvh.parse(gen_pts.upvh)
        bonnet = next(r for r in h_pts.records if r.type == 1 and r.role == 4)
        rot_t = struct.unpack_from("<12f", h_pts.table("bodies")[bonnet.body], 0)
        # Pure-X rotation: row 0 is (1, 0, 0), and sin(theta) != 0.
        self.assertAlmostEqual(rot_t[0], 1.0, places=5)
        self.assertAlmostEqual(rot_t[1], 0.0, places=5)
        self.assertAlmostEqual(rot_t[2], 0.0, places=5)
        self.assertGreater(abs(rot_t[6]), 0.1)

    def test_default_seed_lights_and_invariants(self):
        layout = _synthetic_layout()
        layout.lights = hg.default_seed_lights(layout)
        self.assertGreaterEqual(len(layout.lights), 10)
        gen = hg.generate_hierarchy(layout, spool_id=344, uid_prefix=b"seed")
        self.assertEqual(hg.validate_invariants(gen.upvh), [])
        h = upvh.parse(gen.upvh)
        self.assertEqual(h.counts["lights"], len(layout.lights))

    def test_cli_wiring_and_carstore_isolation(self):
        from dsfforza.build import builder_version, carstore, port_batch, port_car
        from dsfforza.convert.forza2dsf.conversion import ConvertOptions

        self.assertFalse(ConvertOptions().host_free_hierarchy)
        pc_default = port_car.build_parser().parse_args(["--dsf", "v.sp", "--out", "o.sp", "--car", "NIS_370Z_10"])
        self.assertFalse(pc_default.host_free_hierarchy)
        pc_hf = port_car.build_parser().parse_args(
            ["--dsf", "v.sp", "--out", "o.sp", "--car", "NIS_370Z_10", "--host-free-hierarchy"]
        )
        self.assertTrue(pc_hf.host_free_hierarchy)

        pb_default = port_batch.build_parser().parse_args(["build", "--out", "out/b", "--car", "NIS_370Z_10"])
        self.assertFalse(pb_default.host_free_hierarchy)
        pb_hf = port_batch.build_parser().parse_args(
            ["build", "--out", "out/b", "--car", "NIS_370Z_10", "--host-free-hierarchy"]
        )
        self.assertTrue(pb_hf.host_free_hierarchy)

        base_job = {
            "builder": "git 0123456789abcdef0123456789abcdef01234567",
            "media": "NIS_370Z_10",
            "game": "FH1",
            "source": {"where": "FH1", "path": "media/cars/NIS_370Z_10.zip"},
            "port_options": ["--vehicle-buffer", "--damage"],
            "requested_options": ["--vehicle-buffer", "--damage"],
        }
        hf_job = {
            **base_job,
            "port_options": ["--vehicle-buffer", "--damage", "--host-free-hierarchy"],
            "requested_options": ["--vehicle-buffer", "--damage", "--host-free-hierarchy"],
        }
        full_hf_job = {
            **base_job,
            "port_options": ["--vehicle-buffer", "--damage", "--host-free"],
            "requested_options": ["--vehicle-buffer", "--damage", "--host-free"],
        }
        self.assertNotEqual(builder_version.car_key(base_job), builder_version.car_key(hf_job))
        self.assertNotEqual(builder_version.car_key(base_job), builder_version.car_key(full_hf_job))
        self.assertNotEqual(builder_version.car_key(hf_job), builder_version.car_key(full_hf_job))
        self.assertIsNotNone(builder_version.why_not(base_job, hf_job))
        self.assertIsNotNone(builder_version.why_not(base_job, full_hf_job))
        self.assertIsNotNone(builder_version.why_not(hf_job, full_hf_job))
        store = carstore.Store(Path("out/_dummy_store"))
        self.assertNotEqual(store.folder(base_job), store.folder(hf_job))
        self.assertNotEqual(store.folder(base_job), store.folder(full_hf_job))
        self.assertNotEqual(store.folder(hf_job), store.folder(full_hf_job))

        # Host-free is now the default for port_car/port_batch; --legacy-host opts out;
        # explicit --host <id> implies legacy donor mode unless paired with --host-free.
        self.assertEqual(port_car.HOST_FREE_TEMPLATE_ID, 266)
        self.assertEqual(port_car.HOST_FREE_SOUND_FALLBACK_ID, 236)
        self.assertTrue(pc_default.host_free)
        pc_legacy = port_car.build_parser().parse_args(
            ["--dsf", "v.sp", "--out", "o.sp", "--car", "NIS_370Z_10", "--legacy-host"]
        )
        self.assertFalse(pc_legacy.host_free)
        pc_full_hf = port_car.build_parser().parse_args(
            ["--dsf", "v.sp", "--out", "o.sp", "--car", "NIS_370Z_10", "--host-free"]
        )
        self.assertTrue(pc_full_hf.host_free)
        self.assertTrue(pb_default.host_free)
        pb_legacy = port_batch.build_parser().parse_args(
            ["build", "--out", "out/b", "--car", "NIS_370Z_10", "--legacy-host"]
        )
        self.assertFalse(pb_legacy.host_free)
        pb_full_hf = port_batch.build_parser().parse_args(
            ["build", "--out", "out/b", "--car", "NIS_370Z_10", "--host-free"]
        )
        self.assertTrue(pb_full_hf.host_free)

        from unittest import mock

        from dsfforza.build import host_select as hs

        with (
            mock.patch.object(hs, "survey", return_value=[{"id": 266, "model": "ASYM_Desanne_2007_Civ"}]),
            mock.patch.object(hs, "forza_info", return_value={"media": "NIS_370Z_10"}),
            mock.patch.object(hs, "same_vehicle", return_value=None),
            mock.patch.object(hs, "rank", side_effect=AssertionError("rank must be skipped for --host-free")),
        ):
            host, sound, choice, _ = port_car._pick_hosts(
                pc_full_hf, "NIS_370Z_10", "FH1", Path(), Path("fake.slt"), [], lambda *_: None
            )
        self.assertEqual(host, 266)
        self.assertEqual(sound, port_car.HOST_FREE_SOUND_FALLBACK_ID)
        self.assertEqual(choice["mode"], "host-free")
        self.assertEqual(choice["template"], 266)

        pc_override = port_car.build_parser().parse_args(
            ["--dsf", "v.sp", "--out", "o.sp", "--car", "NIS_370Z_10", "--host-free", "--host", "227"]
        )
        self.assertTrue(pc_override.host_free)
        with (
            mock.patch.object(hs, "survey", return_value=[{"id": 227, "model": "Nissan_370Z_2009_Civ"}]),
            mock.patch.object(hs, "forza_info", return_value={"media": "NIS_370Z_10"}),
            mock.patch.object(hs, "same_vehicle", return_value=None),
            mock.patch.object(hs, "rank", side_effect=AssertionError("rank must be skipped for forced --host")),
        ):
            host_ov, sound_ov, choice_ov, _ = port_car._pick_hosts(
                pc_override, "NIS_370Z_10", "FH1", Path(), Path("fake.slt"), [], lambda *_: None
            )
        self.assertEqual(host_ov, 227)
        self.assertEqual(sound_ov, port_car.HOST_FREE_SOUND_FALLBACK_ID)
        self.assertEqual(choice_ov["mode"], "forced")

    def test_split_wheel_hubs_allow_empty_on_generated_skeleton(self):
        from dsfforza.convert.forza2dsf.entry import split_wheel_hubs
        from dsfforza.formats.chnk import Entry

        layout = _synthetic_layout(split_rear_wheel=True)
        gen = hg.generate_hierarchy(layout, spool_id=346, uid_prefix=b"spnr")
        fm = hg.build_modl_skeleton(gen, kind=0)
        im = hg.build_modl_skeleton(gen, kind=1)
        em = hg.build_modl_skeleton(gen, kind=2)

        def _vehc(nonr_children):
            drsp = Entry("DRSP", 0, 0, 1, 2, None, children=[])
            return Entry(
                "VEHC",
                0,
                0,
                1,
                2,
                "SPNR",
                children=[
                    Entry("NONR", 0, 0, 1, 2, None, children=nonr_children),
                    Entry("MDXN", 0, 0, 1, 2, None, children=[drsp]),
                ],
            )

        full = _vehc([Entry("UPVH", 0, 0, 1, 2, None, payload=gen.upvh), Entry("MODL", 0, 0, 1, 2, None, payload=fm)])
        interior = _vehc([Entry("MODL", 0, 0, 1, 2, None, payload=im)])
        exterior = _vehc([Entry("MODL", 0, 0, 1, 2, None, payload=em)])

        # Default allow_empty=False still rejects empty MODL skeletons (preserves vanilla guard).
        self.assertEqual(split_wheel_hubs(None, full, exterior, interior, b"spnr", corners=("RF", "RR")), {})
        # allow_empty=True splits both axles cleanly on the generated skeleton.
        split = split_wheel_hubs(None, full, exterior, interior, b"spnr", corners=("RF", "RR"), allow_empty=True)
        self.assertEqual(set(split), {"RF", "RR"})
        new_upvh = full.children[0].children[0].payload
        new_fm = full.children[0].children[1].payload
        new_em = exterior.children[0].children[0].payload
        self.assertEqual(
            hg.validate_invariants(new_upvh, full_modl=new_fm, int_modl=im, ext_modl=new_em, strict_modl=True),
            [],
        )

    def test_finalize_host_free_upvh_undoes_double_transforms_and_keeps_independent(self):
        from types import SimpleNamespace

        layout = _synthetic_layout(has_spoiler=True)
        gen = hg.generate_hierarchy(layout, spool_id=345, uid_prefix=b"finz")
        h0 = upvh.parse(gen.upvh)
        bonnet = next(r for r in h0.records if r.type == 1 and r.role == 4)
        spoiler = next(r for r in h0.records if r.type == 1 and r.role == 124)
        m46 = next(r for r in h0.records if r.type == 3 and r.role == 46)
        orig_bonnet_piv = struct.unpack_from("<3f", h0.table("hinges")[bonnet.hinge], 0)
        orig_m46_pos = struct.unpack_from("<3f", h0.table("markers")[m46.marker], 0)
        orig_hull = gen.upvh[
            h0.pdl_offset + 0x10 + h0.records[0].collision : h0.pdl_offset + 0x10 + h0.records[0].collision + 0x1F0
        ]

        # Simulate double-transform corruption on bonnet hinge, role-46 marker, and root hull.
        corrupted = bytearray(gen.upvh)
        struct.pack_into("<3f", corrupted, h0.offsets["hinges"] + bonnet.hinge * 0x30, 9.0, 9.0, 9.0)
        struct.pack_into("<3f", corrupted, h0.offsets["markers"] + m46.marker * 0x20, 8.0, 8.0, 8.0)
        hull_at = h0.pdl_offset + 0x10 + h0.records[0].collision
        struct.pack_into("<f", corrupted, hull_at + 8, 99.0)

        # Fake DamagePlan with an independent group on role 124 (spoiler) that must stay untouched.
        ind = SimpleNamespace(groups={(max(spoiler.slot, 0), spoiler.model): SimpleNamespace(pivot=(0.0, 0.7, -2.0))})
        dmg = SimpleNamespace(
            independent=ind,
            car=SimpleNamespace(scene=None),
            swinging=set(),
            boxes={},
            panels={},
            opts=SimpleNamespace(hull=True),
            forza_hull_box=layout.body_box,
        )
        fixed = hg.finalize_host_free_upvh(bytes(corrupted), dmg, gen)
        hf = upvh.parse(fixed)
        got_bonnet_piv = struct.unpack_from("<3f", hf.table("hinges")[bonnet.hinge], 0)
        got_m46_pos = struct.unpack_from("<3f", hf.table("markers")[m46.marker], 0)
        got_hull = fixed[
            hf.pdl_offset + 0x10 + hf.records[0].collision : hf.pdl_offset + 0x10 + hf.records[0].collision + 0x1F0
        ]
        for a, b in zip(got_bonnet_piv, orig_bonnet_piv, strict=True):
            self.assertAlmostEqual(a, b, places=5)
        for a, b in zip(got_m46_pos, orig_m46_pos, strict=True):
            self.assertAlmostEqual(a, b, places=5)
        self.assertEqual(got_hull, orig_hull)

    def test_detect_exterior_panels_headlight_split_dummy_and_centreline_mirror(self):
        def _tri(lo, hi):
            return np.array([[[lo[0], lo[1], lo[2]], [hi[0], lo[1], hi[2]], [hi[0], hi[1], hi[2]]]], dtype=float)

        body_box = Box((-1.0, -0.4, -2.5), (1.0, 1.0, 2.5))
        sec_tris = {
            # Merged both-sides + front-and-rear glasslhl (like CHE_Express2500Cargo_05 / BUS_TOUR_12).
            "glasslhl": np.concatenate(
                [
                    _tri((0.55, 0.10, 2.10), (0.90, 0.30, 2.40)),
                    _tri((-0.90, 0.10, 2.10), (-0.55, 0.30, 2.40)),
                    _tri((0.55, 0.10, -2.40), (0.90, 0.30, -2.10)),
                    _tri((-0.90, 0.10, -2.40), (-0.55, 0.30, -2.10)),
                ],
                axis=0,
            ),
            # Origin-dummy cubes (like FH1 traffic/utility placeholders) must be rejected.
            "headlightl": _tri((-0.10, -0.25, -0.05), (0.10, -0.05, 0.15)),
            "headlightr": _tri((-0.10, -0.25, -0.05), (0.10, -0.05, 0.15)),
            # Centreline interior rearview mirror (like MAZ_MX5SL_10) must be rejected.
            "mirrorl": _tri((-0.08, 0.48, 0.48), (0.08, 0.60, 0.73)),
            # Real exterior right wing mirror must be kept.
            "mirrorr": _tri((-1.05, 0.22, 0.45), (-0.85, 0.36, 0.62)),
        }
        panels, _ = hg._detect_exterior_panels(sec_tris, Path(), body_box)
        self.assertIn(50, panels)
        self.assertIn(51, panels)
        self.assertGreater(panels[50].lo[0], 0.5)
        self.assertLess(panels[51].hi[0], -0.5)
        self.assertGreater(panels[50].lo[2], 2.0)
        self.assertGreater(panels[51].lo[2], 2.0)
        self.assertNotIn(40, panels)
        self.assertIn(41, panels)

    def test_validate_invariants_catches_wheel_alignment_and_dead_modl_parts(self):
        layout = _synthetic_layout()
        gen = hg.generate_hierarchy(layout, spool_id=343, uid_prefix=b"invt")
        fm = hg.build_modl_skeleton(gen, kind=0)
        self.assertEqual(hg.validate_invariants(gen.upvh, full_modl=fm, strict_modl=True), [])

        # Corrupt wheel hinge pivot X by 5 cm -> caught by strict_wheels=True.
        t = Tree.decode(gen.upvh)
        fsusp = next(n for n in t.root.children[1].children if n.record.role == 188)
        w28 = fsusp.children[0].children[0]
        hg_buf = bytearray(w28.entries["hinges"])
        struct.pack_into("<f", hg_buf, 0, struct.unpack_from("<f", hg_buf, 0)[0] + 0.05)
        w28.entries["hinges"] = bytes(hg_buf)
        bad_wheel = t.encode(derive_flags=True)
        errs = hg.validate_invariants(bad_wheel)
        self.assertTrue(any("hinge.pivot != wheel.hub" in e for e in errs), errs)

        # Add an unreferenced dead part to full_modl -> caught by strict_modl=True.
        extra = dataclasses.replace(gen, full_part_uids=[*gen.full_part_uids, hg.vanilla_like_uid(b"dead", 99)])
        dead_fm = hg.build_modl_skeleton(extra, kind=0)
        self.assertEqual(hg.validate_invariants(gen.upvh, full_modl=dead_fm, strict_modl=False), [])
        errs_dead = hg.validate_invariants(gen.upvh, full_modl=dead_fm, strict_modl=True)
        self.assertTrue(any("unreferenced dead part" in e for e in errs_dead), errs_dead)

    def test_host_free_field_norm_box_zero_self_distance_and_skips_synthetic_wings(self):
        from dsfforza.convert.damage import host as dmg_host
        from dsfforza.convert.damage import plan_fields
        from dsfforza.convert.damage.core import PAINT_REACH
        from dsfforza.convert.damage.uv import closest_on_triangle

        # body_box excludes exterior mirrors; forza_box is 15% wider in X (mirrors included).
        base = _synthetic_layout(doors=2)
        fender_tri = np.array([[0.90, 0.10, 1.20], [0.90, 0.35, 1.20], [0.90, 0.10, 1.70]], dtype=np.float64)
        liner_tri = np.array([[0.82, 0.05, 1.25], [0.82, 0.30, 1.25], [0.82, 0.05, 1.65]], dtype=np.float64)
        chassis_tris = np.stack([fender_tri, liner_tri], axis=0)
        chassis_paint = np.array([True, False], dtype=bool)
        layout = dataclasses.replace(
            base,
            panel_tris={38: chassis_tris},
            panel_tris_paint={38: chassis_paint},
        )
        gen = hg.generate_hierarchy(layout, spool_id=347, uid_prefix=b"hfnb")
        fm = hg.build_modl_skeleton(gen, kind=0)
        panels = dmg_host.host_panels(gen.upvh, fm)

        bb = layout.body_box
        forza_box = Box((bb.lo[0] * 1.15, bb.lo[1], bb.lo[2]), (bb.hi[0] * 1.15, bb.hi[1], bb.hi[2]))

        # With norm_box=forza_box, the car's own fender centroid has 0.0 distance to its HostField tri.
        f = plan_fields._build_host_free_field(panels, layout, gen.upvh, norm_box=forza_box)
        self.assertEqual(f.box, forza_box)
        cent = fender_tri.mean(axis=0)
        q_forza = tuple((cent[a] - forza_box.centre[a]) / (forza_box.size[a] * 0.5) for a in range(3))
        chassis_pair = gen.role_to_pair[38]
        chassis_entries = [t for t in f.tris if t[1] == chassis_pair]
        self.assertEqual(len(chassis_entries), 2)
        self.assertEqual([t[3] for t in chassis_entries], [True, False])
        d2, _ = closest_on_triangle(q_forza, *chassis_entries[0][0])
        self.assertAlmostEqual(math.sqrt(d2), 0.0, places=12)

        # Contrast: normalizing HostField with layout.body_box while querying in forza_box causes
        # > PAINT_REACH inward shift at the outer fender plane.
        f_old = plan_fields._build_host_free_field(panels, layout, gen.upvh)
        old_chassis = [t for t in f_old.tris if t[1] == chassis_pair]
        d2_old, _ = closest_on_triangle(q_forza, *old_chassis[0][0])
        self.assertGreater(math.sqrt(d2_old), PAINT_REACH)

        # Synthetic 12-tri AABB faces for all SWINGS (doors + wings) are skipped when 38 already
        # has real panel_tris (preventing synthetic door boxes from capturing brakes/suspension on
        # doorless cars), while those panels remain registered in f.by_pair.
        swing_pairs = {gen.role_to_pair[r] for r in (31, 32, 33, 34) if r in gen.role_to_pair}
        for sp in swing_pairs:
            self.assertIn(sp, f.by_pair)
        self.assertEqual({t[1] for t in f.tris} & swing_pairs, set())

        # Without real panel_tris on 38, synthetic fallback boxes still emit triangles.
        f_synth = plan_fields._build_host_free_field(panels, base, gen.upvh, norm_box=forza_box)
        self.assertEqual({t[1] for t in f_synth.tris} & swing_pairs, swing_pairs)

    def test_detect_doors_and_wings_paint_priority_axle_bounds_and_proved_fh4_doors(self):
        from types import SimpleNamespace

        from dsfforza.convert import fh4_glass
        from dsfforza.formats import carbin

        def _quad_tris(x0, x1, y0, y1, z0, z1):
            # Outward side-facing quad at x=x0..x1 (placed coords after -x, -z flip).
            # Invert Forza->placed transform: forza_x = -placed_x, forza_z = -placed_z.
            if x0 >= 0.0:
                p0, p1, p2, p3 = (-x0, y0, -z1), (-x1, y0, -z0), (-x1, y1, -z0), (-x0, y1, -z1)
            else:
                p0, p1, p2, p3 = (-x0, y0, -z0), (-x1, y0, -z1), (-x1, y1, -z1), (-x0, y1, -z0)
            return [p0, p1, p2, p3], [0, 1, 2, 0, 2, 3]

        def _build_body(pieces):
            verts = []
            subs = []
            for mat, coords, door_bone in pieces:
                pts, idxs = _quad_tris(*coords)
                base = len(verts)
                verts.extend(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in pts)
                shifted = [i + base for i in idxs]
                if door_bone is not None:
                    origin = fh4_glass.DoorDraw(0, "p", 0, "Doors", "doorlf", "carpaint_standard", door_bone, ())
                    subs.append(fh4_glass.DoorSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, shifted, origin))
                else:
                    subs.append(carbin.SubSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, shifted))
            sec = carbin.Section("body", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, [], subs)
            return SimpleNamespace(body=[sec])

        body_box = Box((-0.95, -0.40, -2.20), (0.95, 0.70, 2.20))
        front_z, rear_z = 1.30, -1.30
        front_rad, rear_rad = 0.65, 0.35  # front_rad (0.65) > 0.22 * wb (0.572)
        place = SimpleNamespace(dy=0.0, dz=0.0)

        # 1. Paint priority for wings & doors, and rear-quarter axle-bound rejection (2-door).
        car_2d = _build_body(
            [
                # +x wing: large unpainted wheel-well liner (area ~0.50) vs smaller painted wing (area ~0.24).
                ("black", (0.80, 0.80, -0.20, 0.30, 0.85, 1.85), None),
                ("body", (0.92, 0.92, -0.10, 0.30, 0.90, 1.50), None),
                # -x wing: ONLY an unpainted wheel-well liner (area ~0.50) -> must be rejected for 34.
                ("black", (-0.80, -0.80, -0.20, 0.30, 0.85, 1.85), None),
                # +x door: large unpainted inner trim (area ~0.60) vs smaller painted door (area ~0.40).
                ("black", (0.78, 0.78, -0.20, 0.40, -0.60, 0.40), None),
                ("body", (0.92, 0.92, -0.15, 0.35, -0.40, 0.40), None),
                # -x door window: painted rear quarter extending behind rear_z (-1.80 < -1.30) -> must be rejected!
                ("body", (-0.92, -0.92, -0.15, 0.45, -1.80, 0.40), None),
            ]
        )
        paint_2d: dict[int, np.ndarray] = {}
        panels_2d, pts_2d, chassis_2d = hg._detect_doors_and_wings(
            car_2d,
            place,
            body_box,
            front_z,
            rear_z,
            doors=2,
            front_rad=front_rad,
            rear_rad=rear_rad,
            panel_tris_paint=paint_2d,
        )
        # +x wing picked the painted fender (x ~ 0.92), NOT the larger unpainted liner (x ~ 0.80).
        self.assertIn(33, pts_2d)
        self.assertAlmostEqual(panels_2d[33].centre[0], 0.92, places=4)
        self.assertTrue(paint_2d[33].all())
        # -x wing rejected the unpainted liner and fell back to synthetic box bounded by front_z - front_rad.
        self.assertNotIn(34, pts_2d)
        self.assertAlmostEqual(panels_2d[34].lo[2], front_z - front_rad, places=5)
        # +x door picked the painted outer skin (x ~ 0.92) over the larger unpainted inner trim.
        self.assertIn(31, pts_2d)
        self.assertAlmostEqual(panels_2d[31].centre[0], 0.92, places=4)
        self.assertTrue(paint_2d[31].all())
        # -x door rejected the rear quarter extending behind rear_z -> synthetic fallback, rear quarter stays on chassis.
        self.assertNotIn(32, pts_2d)
        self.assertGreater(len(chassis_2d), 0)
        self.assertEqual(len(paint_2d[38]), len(chassis_2d) // 3)
        # Chassis contains both unpainted liners/trim (False) and the rejected painted rear quarter (True).
        self.assertTrue(paint_2d[38].any() and not paint_2d[38].all())

        # 2. 4-door rear door axle bound: box.lo[2] >= rear_z - rear_rad accepted, < rear_z - rear_rad rejected.
        car_4d = _build_body(
            [
                # +x rear door: lo_z = -1.50 >= rear_z - rear_rad (-1.65) -> accepted for 54.
                ("body", (0.92, 0.92, -0.15, 0.45, -1.50, -0.50), None),
                # -x rear quarter: lo_z = -1.90 < rear_z - rear_rad (-1.65) -> rejected for 55.
                ("body", (-0.92, -0.92, -0.15, 0.45, -1.90, -0.30), None),
            ]
        )
        _, pts_4d, _ = hg._detect_doors_and_wings(
            car_4d, place, body_box, front_z, rear_z, doors=4, front_rad=front_rad, rear_rad=rear_rad
        )
        self.assertIn(54, pts_4d)
        self.assertNotIn(55, pts_4d)

        # 3. Proved FH4 DoorSection subsections are claimed directly (including small <0.05 m^2 handles).
        car_fh4 = _build_body(
            [
                # Huge non-DoorSection painted side panel in door window that would win by area alone.
                ("body_fh4", (0.90, 0.90, -0.25, 0.55, -0.80, 0.60), None),
                # Proved boneDoorLF painted skin (smaller) + tiny unpainted handle (< 0.05 m^2).
                ("body_fh4", (0.93, 0.93, -0.10, 0.35, -0.35, 0.45), "boneDoorLF"),
                ("dsf_trim_art", (0.94, 0.94, 0.15, 0.22, -0.25, -0.10), "boneDoorLF"),
                # Proved boneDoorRF painted skin.
                ("body_fh4", (-0.93, -0.93, -0.10, 0.35, -0.35, 0.45), "boneDoorRF"),
            ]
        )
        paint_fh4: dict[int, np.ndarray] = {}
        panels_fh4, pts_fh4, _ = hg._detect_doors_and_wings(
            car_fh4,
            place,
            body_box,
            front_z,
            rear_z,
            doors=2,
            front_rad=front_rad,
            rear_rad=rear_rad,
            panel_tris_paint=paint_fh4,
        )
        self.assertIn(31, pts_fh4)
        self.assertIn(32, pts_fh4)
        # 2 triangles from skin (True) + 2 triangles from handle (False) = 4 triangles on role 31.
        self.assertEqual(len(pts_fh4[31]), 12)
        self.assertEqual(paint_fh4[31].tolist(), [True, True, False, False])
        self.assertAlmostEqual(panels_fh4[31].hi[0], 0.94, places=4)
        self.assertEqual(paint_fh4[32].tolist(), [True, True])

    def test_detect_doors_and_wings_doorless_fender_not_claimed_as_door(self):
        from types import SimpleNamespace

        from dsfforza.convert import fh4_glass
        from dsfforza.formats import carbin

        def _outward_quad(x0, x1, y0, y1, z0, z1, side_sign):
            # Placed quad whose cross(p1-p0, p2-p0) points outward (+x for side_sign>0, -x for <0).
            if side_sign > 0:
                pts = [(-x0, y0, -z1), (-x1, y0, -z0), (-x1, y1, -z0), (-x0, y1, -z1)]
            else:
                pts = [(-x0, y0, -z0), (-x1, y0, -z1), (-x1, y1, -z1), (-x0, y1, -z0)]
            return pts, [0, 1, 2, 0, 2, 3]

        def _build_body(pieces):
            verts, subs = [], []
            for mat, coords, side_sign, door_bone in pieces:
                pts, idxs = _outward_quad(*coords, side_sign)
                base = len(verts)
                verts.extend(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in pts)
                shifted = [i + base for i in idxs]
                if door_bone is not None:
                    origin = fh4_glass.DoorDraw(0, "p", 0, "Doors", "doorlf", "carpaint_standard", door_bone, ())
                    subs.append(fh4_glass.DoorSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, shifted, origin))
                else:
                    subs.append(carbin.SubSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, shifted))
            sec = carbin.Section("body", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, [], subs)
            return SimpleNamespace(body=[sec])

        body_box = Box((-1.00, -0.40, -2.10), (1.00, 0.70, 2.10))
        front_z, rear_z = 1.25, -1.25  # wb = 2.50, fd_z_hi = 0.80, fd_z_hi+0.15 = 0.95
        front_rad, rear_rad = 0.45, 0.45  # fw_z_lo = min(0.70, 0.80) = 0.70 (< fd_z_hi+0.15)
        place = SimpleNamespace(dy=0.0, dz=0.0)

        # 1. LOT_2Eleven_09 pattern: painted front fenders centered in [fw_z_lo, fd_z_hi+0.15]
        #    plus unpainted inner backing in the door zone -> 31/32 claim neither, 33/34 keep fenders.
        car_2eleven = _build_body(
            [
                ("body_fh4", (0.90, 0.90, -0.10, 0.35, 0.55, 1.15), 1.0, None),  # cz=0.85 >= fw_z_lo
                ("body_fh4", (-0.90, -0.90, -0.10, 0.35, 0.55, 1.15), -1.0, None),
                ("dsf_trim_art", (0.88, 0.88, -0.10, 0.35, -0.40, 0.40), 1.0, None),
                ("dsf_trim_art", (-0.88, -0.88, -0.10, 0.35, -0.40, 0.40), -1.0, None),
            ]
        )
        _, pts_2e, _ = hg._detect_doors_and_wings(
            car_2eleven, place, body_box, front_z, rear_z, doors=2, front_rad=front_rad, rear_rad=rear_rad
        )
        self.assertNotIn(31, pts_2e)
        self.assertNotIn(32, pts_2e)
        self.assertIn(33, pts_2e)
        self.assertIn(34, pts_2e)

        # 2. TG_TrackTor_18 pattern: painted front fender crossing front_z (hi_z > front_z)
        #    is rejected by the symmetric front-axle door bound and stays on 33/34.
        car_tractor = _build_body(
            [
                ("body_fh4", (0.85, 0.85, -0.10, 0.45, -0.10, 1.70), 1.0, None),  # cz=0.80, hi_z=1.70 > front_z
                ("body_fh4", (-0.85, -0.85, -0.10, 0.45, -0.10, 1.70), -1.0, None),
            ]
        )
        _, pts_tr, _ = hg._detect_doors_and_wings(
            car_tractor, place, body_box, front_z, rear_z, doors=2, front_rad=front_rad, rear_rad=rear_rad
        )
        self.assertNotIn(31, pts_tr)
        self.assertNotIn(32, pts_tr)
        self.assertIn(33, pts_tr)
        self.assertIn(34, pts_tr)

        # 3. Proved FH4 cab-over DoorSection crossing front_z is still claimed directly for 31/32.
        car_cabover = _build_body(
            [
                ("body_fh4", (0.92, 0.92, -0.10, 0.55, 0.50, 1.55), 1.0, "boneDoorLF"),
                ("body_fh4", (-0.92, -0.92, -0.10, 0.55, 0.50, 1.55), -1.0, "boneDoorRF"),
            ]
        )
        _, pts_co, _ = hg._detect_doors_and_wings(
            car_cabover, place, body_box, front_z, rear_z, doors=2, front_rad=front_rad, rear_rad=rear_rad
        )
        self.assertIn(31, pts_co)
        self.assertIn(32, pts_co)

    def test_detect_doors_and_wings_unpainted_exterior_fender_and_clamshell(self):
        from types import SimpleNamespace

        from dsfforza.formats import carbin

        def _quad(p0, p1, p2, p3):
            # Convert placed DSF coords (x, y, z) to Forza coords (-x, y, -z).
            return [(-p[0], p[1], -p[2]) for p in (p0, p1, p2, p3)], [0, 1, 2, 0, 2, 3]

        def _build_body(pieces):
            verts, subs = [], []
            for mat, quad_pts in pieces:
                pts, idxs = _quad(*quad_pts)
                base = len(verts)
                verts.extend(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in pts)
                subs.append(carbin.SubSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [i + base for i in idxs]))
            sec = carbin.Section("body", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, [], subs)
            return SimpleNamespace(body=[sec])

        body_box = Box((-1.00, -0.40, -2.20), (1.00, 0.70, 2.20))
        front_z, rear_z = 1.30, -1.30
        front_rad = 0.40
        front_hub = (0.75, 0.0, front_z)
        place = SimpleNamespace(dy=0.0, dz=0.0)

        # Horizontal top-facing (+y: (+z) x (+x)) fender above +x wheel hub (rdot > 0, out_x + out_y > 0).
        ext_fender_pos = ((0.65, 0.42, 1.00), (0.65, 0.42, 1.60), (0.95, 0.42, 1.60), (0.95, 0.42, 1.00))
        # Concave wheel-well liner facing downward (-y: (+x) x (+z)) toward +x wheel hub (rdot < 0, larger area).
        liner_pos = ((0.55, 0.38, 0.85), (0.92, 0.38, 0.85), (0.92, 0.38, 1.75), (0.55, 0.38, 1.75))
        # -x side bad candidates: concave liner (-y), inward wall (+x: (+y) x (+z)), Xbox `frame` outward (+y).
        liner_neg = ((-0.92, 0.38, 0.85), (-0.55, 0.38, 0.85), (-0.55, 0.38, 1.75), (-0.92, 0.38, 1.75))
        inward_wall_neg = ((-0.60, -0.10, 1.00), (-0.60, 0.35, 1.00), (-0.60, 0.35, 1.60), (-0.60, -0.10, 1.60))
        frame_out_neg = ((-0.95, 0.42, 1.00), (-0.95, 0.42, 1.60), (-0.65, 0.42, 1.60), (-0.65, 0.42, 1.00))

        # 1. Zero-paint / unpainted-fender car: +x picks exterior carbon fender over larger liner;
        #    -x rejects concave liner, inward wall, and Xbox internal `frame`.
        car_unp = _build_body(
            [
                ("dsf_trim_art", liner_pos),
                ("dsf_trim_art", ext_fender_pos),
                ("dsf_trim_art", liner_neg),
                ("dsf_trim_art", inward_wall_neg),
                ("frame", frame_out_neg),
            ]
        )
        panels_u, pts_u, _ = hg._detect_doors_and_wings(
            car_unp, place, body_box, front_z, rear_z, doors=2, front_rad=front_rad, front_hub=front_hub
        )
        self.assertIn(33, pts_u)
        self.assertAlmostEqual(panels_u[33].hi[1], 0.42, places=4)
        self.assertNotIn(34, pts_u)

        # 2. Large valid unpainted/carbon fender (BUG_VeyronSS_11@fh1 pattern) beats a tiny
        #    painted speck, while a painted downward suspension arm/spring (CAN_Maverick_18)
        #    with out_xy <= 0 is rejected outright.
        painted_speck_pos = ((0.84, 0.45, 1.05), (0.84, 0.45, 1.55), (0.98, 0.45, 1.55), (0.98, 0.45, 1.05))
        painted_down_neg = ((-0.95, 0.20, 1.00), (-0.65, 0.20, 1.00), (-0.65, 0.20, 1.60), (-0.95, 0.20, 1.60))
        car_mix = _build_body(
            [
                ("carbon_fiber", ext_fender_pos),
                ("body", painted_speck_pos),
                ("body_fh4", painted_down_neg),
            ]
        )
        panels_m, pts_m, _ = hg._detect_doors_and_wings(
            car_mix, place, body_box, front_z, rear_z, doors=2, front_rad=front_rad, front_hub=front_hub
        )
        self.assertIn(33, pts_m)
        self.assertAlmostEqual(panels_m[33].hi[1], 0.42, places=4)
        self.assertNotIn(34, pts_m)

        # 3. Clamshell hood / under-hood liner (within MOUNT_TOUCH) rejects unpainted inner
        #    geometry, while an exterior fender extending well outside hood_box is kept.
        clamshell_hood = Box((-0.94, -0.05, 0.50), (0.94, 0.55, 2.00))  # 10 mm inside fender (<= MOUNT_TOUCH)
        narrow_hood = Box((-0.50, -0.05, 0.50), (0.50, 0.55, 2.00))
        car_clam = _build_body([("dsf_trim_art", ext_fender_pos)])
        _, pts_clam, _ = hg._detect_doors_and_wings(
            car_clam,
            place,
            body_box,
            front_z,
            rear_z,
            doors=2,
            front_rad=front_rad,
            front_hub=front_hub,
            hood_box=clamshell_hood,
        )
        self.assertNotIn(33, pts_clam)
        _, pts_narrow, _ = hg._detect_doors_and_wings(
            car_clam,
            place,
            body_box,
            front_z,
            rear_z,
            doors=2,
            front_rad=front_rad,
            front_hub=front_hub,
            hood_box=narrow_hood,
        )
        self.assertIn(33, pts_narrow)

    def test_single_proved_fh4_door_stays_swinging_without_partner(self):
        from dataclasses import replace
        from types import SimpleNamespace

        from dsfforza.convert import fh4_glass
        from dsfforza.convert.damage import plan as plan_mod
        from dsfforza.convert.damage.host import host_panels
        from dsfforza.convert.damage.plan_fields import _build_host_free_field
        from dsfforza.formats import carbin

        # Build a synthetic single-door car (bmw_isetta_62 / LOT_Eleven_56 pattern):
        # proved boneDoorLF (+x, role 31) has >= PART_MIN_AREA, while -x (role 32) has no door.
        def _side_quad(x, y0, y1, z0, z1, sign):
            if sign > 0:
                pts = [(-x, y0, -z1), (-x, y0, -z0), (-x, y1, -z0), (-x, y1, -z1)]
            else:
                pts = [(-x, y0, -z0), (-x, y0, -z1), (-x, y1, -z1), (-x, y1, -z0)]
            return [carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in pts]

        verts = _side_quad(0.90, -0.10, 0.45, -0.40, 0.50, 1.0) + _side_quad(-0.90, -0.10, 0.45, -1.80, -0.80, -1.0)
        door_origin = fh4_glass.DoorDraw(0, "p", 0, "Doors", "doorlf", "carpaint_standard", "boneDoorLF", ())
        subs = [
            fh4_glass.DoorSection("body_fh4", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3], door_origin),
            carbin.SubSection("body_fh4", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [4, 5, 6, 4, 6, 7]),
        ]
        body_sec = carbin.Section("body", (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), verts, [], subs)
        car = SimpleNamespace(
            name="SYN_SingleDoor",
            body=[body_sec],
            scene=SimpleNamespace(door_bones=("boneDoorLF",), panel_groups=None),
        )
        place = SimpleNamespace(dy=0.0, dz=0.0)
        base = _synthetic_layout(doors=2)
        dw_paint: dict[int, np.ndarray] = {}
        dw_panels, dw_pts, chassis_pts = hg._detect_doors_and_wings(
            car, place, base.body_box, 1.30, -1.30, doors=2, panel_tris_paint=dw_paint
        )
        panels_map = dict(base.panels)
        panels_map.update(dw_panels)
        panel_tris = {r: pts.reshape(-1, 3, 3) for r, pts in dw_pts.items() if len(pts)}
        panel_tris[38] = chassis_pts.reshape(-1, 3, 3)
        layout = replace(base, panels=panels_map, panel_tris=panel_tris, panel_tris_paint=dw_paint)
        gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"sgl1")
        modl = hg.build_modl_skeleton(gen, kind=0)
        panels = host_panels(gen.upvh, modl)
        field = _build_host_free_field(panels, layout, gen.upvh, norm_box=layout.body_box)

        dmg = object.__new__(plan_mod.DamagePlan)
        dmg._host_free_mesh = True
        dmg.car = car
        dmg.place = place
        dmg.upvh = gen.upvh
        dmg.panels = panels
        dmg.full_field = dmg.ext_field = field
        dmg.forza_box = layout.body_box
        dmg.chassis = (0, 0)
        dmg._host_cache = None
        dmg._assign = {}
        dmg._members = {}
        dmg._grids = {}
        dmg.swinging = set()
        dmg.report = {"panels": {}}
        dmg.independent = None
        dmg.log = lambda *_a: None
        dmg.assignment(car.body, 1)

        self.assertIn(gen.role_to_pair[31], dmg.swinging)
        self.assertNotIn(gen.role_to_pair[32], dmg.swinging)

    @staticmethod
    def _build_door_test_body(pieces):
        from types import SimpleNamespace

        from dsfforza.convert import fh4_glass
        from dsfforza.formats import carbin

        verts, subs = [], []
        for mat, x, y0, y1, z0, z1, sign, bone in pieces:
            base = len(verts)
            if sign > 0:
                pts = [(-x, y0, -z1), (-x, y0, -z0), (-x, y1, -z0), (-x, y1, -z1)]
            else:
                pts = [(-x, y0, -z0), (-x, y0, -z1), (-x, y1, -z1), (-x, y1, -z0)]
            verts.extend(carbin.Vertex(p, (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in pts)
            idxs = [base + i for i in (0, 1, 2, 0, 2, 3)]
            if bone is not None:
                origin = fh4_glass.DoorDraw(0, "p", 0, "Doors", "door", "carpaint_standard", bone, ())
                subs.append(fh4_glass.DoorSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, idxs, origin))
            else:
                subs.append(carbin.SubSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, idxs))
        return SimpleNamespace(body=[carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), verts, [], subs)])

    def test_front_door_pair_alignment_and_cabin_anchor(self):
        from types import SimpleNamespace

        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-0.92, -0.33, -1.93), (0.92, 0.98, 2.35))
        front_z, rear_z = 1.42, -1.19

        # 1. CIT_DS4_11 pattern: right rear painted skin slightly larger than right front skin,
        #    while cabin_z sits inside the front door span -> both 31 and 32 select front doors.
        car_ds4 = self._build_door_test_body(
            [
                ("body", 0.90, -0.24, 0.37, -0.02, 1.03, 1.0, None),  # +x front (0.64 m^2)
                ("body", 0.90, -0.07, 0.51, -0.92, -0.01, 1.0, None),  # +x rear  (0.53 m^2)
                ("body", -0.90, -0.18, 0.37, -0.02, 1.03, -1.0, None),  # -x front (0.58 m^2)
                ("body", -0.90, -0.16, 0.51, -0.92, -0.01, -1.0, None),  # -x rear  (0.61 m^2 > -x front)
            ]
        )
        p_ds4, pts_ds4, _ = hg._detect_doors_and_wings(
            car_ds4, place, body_box, front_z, rear_z, doors=2, front_rad=0.33, cabin_z=(0.09, 0.52)
        )
        self.assertIn(31, pts_ds4)
        self.assertIn(32, pts_ds4)
        self.assertAlmostEqual(p_ds4[31].lo[2], -0.02, places=4)
        self.assertAlmostEqual(p_ds4[32].lo[2], -0.02, places=4)
        self.assertAlmostEqual(p_ds4[31].hi[2], 1.03, places=4)
        self.assertAlmostEqual(p_ds4[32].hi[2], 1.03, places=4)

        # 2. CHE_Express2500Cargo_05 / GMC_Vandura_83 van pattern: has_side_doors=True,
        #    asymmetric upper left blind-window recess larger than left front cab door,
        #    and right lower cargo door at door height -> 31/32 pick front cab doors,
        #    upper blind-window recesses (above front door Y) are rejected for 52/53,
        #    while the lower right cargo door is claimed for 53.
        van_box = Box((-1.02, -0.46, -2.83), (1.02, 1.31, 2.80))
        car_van = self._build_door_test_body(
            [
                ("body", 0.98, -0.25, 0.21, 0.42, 1.46, 1.0, None),  # +x front cab door
                ("body", -0.98, -0.25, 0.21, 0.42, 1.46, -1.0, None),  # -x front cab door
                ("body", 0.95, 0.57, 1.16, -0.95, 0.31, 1.0, None),  # +x upper blind window recess
                ("body", -0.95, 0.57, 1.15, -0.36, 0.31, -1.0, None),  # -x upper blind window recess
                ("body", -0.99, -0.24, 0.21, -0.40, 0.41, -1.0, None),  # -x lower right cargo door
            ]
        )
        p_van, pts_van, _ = hg._detect_doors_and_wings(
            car_van,
            place,
            van_box,
            1.83,
            -1.60,
            doors=2,
            has_side_doors=True,
            front_rad=0.37,
            rear_rad=0.37,
            cabin_z=(0.65, 1.08),
        )
        self.assertIn(31, pts_van)
        self.assertIn(32, pts_van)
        self.assertAlmostEqual(p_van[31].lo[2], 0.42, places=4)
        self.assertAlmostEqual(p_van[32].lo[2], 0.42, places=4)
        self.assertNotIn(52, pts_van)
        self.assertIn(53, pts_van)
        self.assertAlmostEqual(p_van[53].lo[2], -0.40, places=4)
        self.assertAlmostEqual(p_van[53].hi[2], 0.41, places=4)

        # 3. HYU_Veloster_12 genuinely asymmetric 3-door pattern: longer left door and shorter
        #    right front door both overlap cabin_z and share front shut line -> both preserved.
        car_vel = self._build_door_test_body(
            [
                ("body", 0.90, -0.13, 0.36, -0.36, 0.97, 1.0, None),  # +x long driver door
                ("body", -0.90, -0.13, 0.35, -0.12, 0.97, -1.0, None),  # -x shorter front door
                ("body", -0.90, -0.09, 0.40, -0.94, -0.12, -1.0, None),  # -x rear door
            ]
        )
        p_vel, pts_vel, _ = hg._detect_doors_and_wings(
            car_vel, place, body_box, 1.44, -1.21, doors=2, front_rad=0.33, cabin_z=(0.06, 0.49)
        )
        self.assertIn(31, pts_vel)
        self.assertIn(32, pts_vel)
        self.assertAlmostEqual(p_vel[31].lo[2], -0.36, places=4)
        self.assertAlmostEqual(p_vel[32].lo[2], -0.12, places=4)

    def test_front_door_sill_bus_and_single_proved_partner(self):
        from types import SimpleNamespace

        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-0.92, -0.33, -1.93), (0.92, 0.98, 2.35))

        # 4. EAE_Speedster_12 sill-vs-door pattern: a larger low sill overlaps cabin_z on -x,
        #    while the real right door aligns in Z and Y with the left door -> real door wins.
        car_eae = self._build_door_test_body(
            [
                ("body", 0.82, 0.13, 0.47, -0.59, 0.24, 1.0, None),  # +x door
                ("body", -0.82, 0.13, 0.39, -0.58, 0.24, -1.0, None),  # -x door (split, smaller)
                ("body", -0.80, -0.11, 0.13, -0.73, 0.94, -1.0, None),  # -x low sill (larger!)
            ]
        )
        p_eae, pts_eae, _ = hg._detect_doors_and_wings(
            car_eae, place, body_box, 1.34, -1.10, doors=2, front_rad=0.33, cabin_z=(-0.53, -0.10)
        )
        self.assertIn(31, pts_eae)
        self.assertIn(32, pts_eae)
        self.assertAlmostEqual(p_eae[31].hi[2], 0.24, places=4)
        self.assertAlmostEqual(p_eae[32].hi[2], 0.24, places=4)

        # 5. BUS_TOUR_12 cab-over pattern: cabin_z lies ahead of front_z while asymmetric
        #    under-floor luggage bays sit between axles -> neither 31 nor 32 claims bays.
        bus_box = Box((-1.28, -0.29, -6.80), (1.28, 3.26, 7.07))
        car_bus = self._build_door_test_body(
            [
                ("body", 1.26, -0.25, 1.41, -3.20, -1.39, 1.0, None),
                ("body", -1.26, -0.25, 1.41, -1.38, 0.69, -1.0, None),
            ]
        )
        _, pts_bus, _ = hg._detect_doors_and_wings(
            car_bus, place, bus_box, 4.27, -4.04, doors=2, front_rad=0.52, cabin_z=(6.05, 6.48)
        )
        self.assertNotIn(31, pts_bus)
        self.assertNotIn(32, pts_bus)

        # 6. Single proved FH4 door (LOT_Eleven_56 / MER_300slr_55 pattern): cabin_z spans
        #    up to +0.05 so the disjoint louver passes the cabin filter and genuinely
        #    exercises _pick_aligned_partner (which rejects it for zero Z overlap with 31),
        #    while an aligned partner is still claimed.
        car_one_disjoint = self._build_door_test_body(
            [
                ("body_fh4", 0.82, 0.12, 0.36, -0.69, -0.13, 1.0, "boneDoorLF"),
                ("body_fh4", -0.82, -0.20, 0.28, -0.01, 0.56, -1.0, None),  # disjoint louver
            ]
        )
        p_1d, pts_1d, _ = hg._detect_doors_and_wings(
            car_one_disjoint, place, body_box, 1.30, -1.07, doors=2, front_rad=0.33, cabin_z=(-0.65, 0.05)
        )
        self.assertIn(31, pts_1d)
        self.assertNotIn(32, pts_1d)
        self.assertNotIn(32, p_1d)

        car_one_match = self._build_door_test_body(
            [
                ("body_fh4", 0.82, 0.12, 0.36, -0.69, -0.13, 1.0, "boneDoorLF"),
                ("body_fh4", -0.82, 0.10, 0.34, -0.67, -0.13, -1.0, None),  # aligned partner
            ]
        )
        _, pts_1m, _ = hg._detect_doors_and_wings(
            car_one_match, place, body_box, 1.30, -1.07, doors=2, front_rad=0.33, cabin_z=(-0.65, 0.05)
        )
        self.assertIn(31, pts_1m)
        self.assertIn(32, pts_1m)

    def test_side_sills_lose_to_vertical_doors_by_outward_yz_area(self):
        from types import SimpleNamespace

        from dsfforza.formats import carbin

        # DOD_2_ViperCC_08 pattern: matching low sills carry more 3D painted area (horizontal
        # top/bottom faces + short vertical face = 0.55 m^2) than the left door (0.47 m^2),
        # but far less outward lateral YZ area (0.22 m^2 vs 0.44/0.47 m^2).
        verts, subs = [], []

        def _add_quad(pts, mat="body"):
            base = len(verts)
            verts.extend(carbin.Vertex((-p[0], p[1], -p[2]), (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in pts)
            subs.append(carbin.SubSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [base + i for i in (0, 1, 2, 0, 2, 3)]))

        def _add_sill(sign):
            # Connected box-like sill: short vertical side (0.20 * 1.11 = 0.22 m^2 YZ)
            # welded to a wide horizontal top step (0.30 * 1.11 = 0.33 m^2 Y) -> 0.55 m^2 3D!
            x_out, x_in = 0.91 * sign, 0.61 * sign
            y_lo, y_hi = -0.16, 0.04
            z_lo, z_hi = -0.68, 0.43
            base = len(verts)
            raw = [
                (x_out, y_lo, z_hi),
                (x_out, y_lo, z_lo),
                (x_out, y_hi, z_lo),
                (x_out, y_hi, z_hi),
                (x_in, y_hi, z_lo),
                (x_in, y_hi, z_hi),
            ]
            verts.extend(carbin.Vertex((-p[0], p[1], -p[2]), (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in raw)
            if sign > 0:
                idxs = [base + i for i in (0, 1, 2, 0, 2, 3, 3, 2, 4, 3, 4, 5)]
            else:
                idxs = [base + i for i in (1, 0, 3, 1, 3, 2, 2, 3, 5, 2, 5, 4)]
            subs.append(carbin.SubSection("body", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, idxs))

        # Left (+x) door: 0.40 * 1.19 = 0.476 m^2 (all lateral YZ)
        _add_quad([(0.95, 0.05, 0.44), (0.95, 0.05, -0.75), (0.95, 0.45, -0.75), (0.95, 0.45, 0.44)])
        # Right (-x) door: 0.50 * 1.20 = 0.600 m^2 (all lateral YZ)
        _add_quad([(-0.95, 0.05, -0.76), (-0.95, 0.05, 0.44), (-0.95, 0.55, 0.44), (-0.95, 0.55, -0.76)])
        # Matching left & right horizontal-heavy sills: 0.555 m^2 3D each, 0.222 m^2 YZ each
        _add_sill(1.0)
        _add_sill(-1.0)

        car = SimpleNamespace(body=[carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), verts, [], subs)])
        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-1.0, -0.18, -2.33), (1.0, 0.94, 2.31))
        panels, pts, _ = hg._detect_doors_and_wings(
            car, place, body_box, 1.25, -1.25, doors=2, front_rad=0.33, cabin_z=(-0.47, -0.04), steer_y=0.49
        )
        self.assertIn(31, pts)
        self.assertIn(32, pts)
        self.assertGreater(panels[31].hi[1], 0.40)
        self.assertGreater(panels[32].hi[1], 0.50)

    def test_sloped_canopy_doors_above_steer_y_beat_lower_sidepods(self):
        from types import SimpleNamespace

        from dsfforza.formats import carbin

        # MAZ_55_787B_91 / MAZ_Furai_08 pattern: real curved canopy doors carry more
        # horizontal XZ area than outward YZ area (yz_out <= xz_abs), but wrap at or above
        # steer_y -> kept over lower vertical sidepods/skirts (which sit below steer_y).
        verts, subs = [], []

        def _add_quad(pts, mat="body"):
            base = len(verts)
            verts.extend(carbin.Vertex((-p[0], p[1], -p[2]), (0.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0)) for p in pts)
            subs.append(carbin.SubSection(mat, 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [base + i for i in (0, 1, 2, 0, 2, 3)]))

        # Sloped upper canopy doors (+x and -x): y=[0.46, 0.63] (>= steer_y=0.42),
        # dx=0.48, dy=0.17 -> xz_abs (~0.38 m^2) > yz_out (~0.13 m^2), paint ~0.40 m^2.
        _add_quad([(0.94, 0.46, 0.83), (0.94, 0.46, 0.04), (0.46, 0.63, 0.04), (0.46, 0.63, 0.83)])
        _add_quad([(-0.94, 0.46, 0.04), (-0.94, 0.46, 0.83), (-0.46, 0.63, 0.83), (-0.46, 0.63, 0.04)])
        # Lower vertical sidepods (+x and -x): y=[-0.09, 0.18], pure vertical YZ (~0.24 m^2).
        _add_quad([(0.90, -0.09, 0.99), (0.90, -0.09, 0.09), (0.90, 0.18, 0.09), (0.90, 0.18, 0.99)])
        _add_quad([(-0.90, -0.09, 0.40), (-0.90, -0.09, 0.99), (-0.90, 0.18, 0.99), (-0.90, 0.18, 0.40)])

        car = SimpleNamespace(body=[carbin.Section("body", (0, 0, 0), (0, 0, 0), (0, 0, 0), verts, [], subs)])
        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-0.96, -0.10, -2.20), (0.96, 0.90, 2.20))
        panels, pts, _ = hg._detect_doors_and_wings(
            car, place, body_box, 1.35, -1.35, doors=2, front_rad=0.33, cabin_z=(0.25, 0.68), steer_y=0.42
        )
        self.assertIn(31, pts)
        self.assertIn(32, pts)
        self.assertAlmostEqual(panels[31].lo[1], 0.46, places=4)
        self.assertAlmostEqual(panels[32].lo[1], 0.46, places=4)
        self.assertAlmostEqual(panels[31].lo[2], 0.04, places=4)
        self.assertAlmostEqual(panels[32].lo[2], 0.04, places=4)

    def test_single_unproved_door_omits_synthetic_partner_and_keeps_swinging(self):
        from dataclasses import replace
        from types import SimpleNamespace

        from dsfforza.convert.damage import plan as plan_mod
        from dsfforza.convert.damage.host import host_panels
        from dsfforza.convert.damage.plan_fields import _build_host_free_field

        # MER_300SLR_55 pattern: real unproved left door (+x, overlapping cabin_z) and a
        # forward right louver (-x, ahead of cabin_z). The absent right door must be omitted
        # from panels (no synthetic fallback partner), so DamagePlan.assignment() keeps the
        # single left door swinging instead of suppressing it via _partner().
        car = self._build_door_test_body(
            [
                ("body", 0.78, 0.15, 0.45, -0.85, -0.02, 1.0, None),  # +x real door (~0.25 m^2)
                ("body", -0.78, -0.20, 0.28, -0.01, 0.56, -1.0, None),  # -x forward louver (outside cabin_z)
            ]
        )
        car.name = "SYN_SingleUnproved"
        car.scene = None
        place = SimpleNamespace(dy=0.0, dz=0.0)
        base = _synthetic_layout(doors=2)
        dw_paint: dict[int, np.ndarray] = {}
        dw_panels, dw_pts, chassis_pts = hg._detect_doors_and_wings(
            car,
            place,
            base.body_box,
            1.30,
            -1.07,
            doors=2,
            front_rad=0.33,
            panel_tris_paint=dw_paint,
            cabin_z=(-0.65, -0.22),
            steer_y=0.42,
        )
        self.assertIn(31, dw_pts)
        self.assertIn(31, dw_panels)
        self.assertNotIn(32, dw_pts)
        self.assertNotIn(32, dw_panels)

        panels_map = {r: b for r, b in base.panels.items() if r not in (31, 32)}
        panels_map.update(dw_panels)
        panel_tris = {r: pts.reshape(-1, 3, 3) for r, pts in dw_pts.items() if len(pts)}
        if len(chassis_pts):
            panel_tris[38] = chassis_pts.reshape(-1, 3, 3)
        layout = replace(base, panels=panels_map, panel_tris=panel_tris, panel_tris_paint=dw_paint)
        gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"slr1")
        self.assertIn(31, gen.role_to_pair)
        self.assertNotIn(32, gen.role_to_pair)
        modl = hg.build_modl_skeleton(gen, kind=0)
        panels = host_panels(gen.upvh, modl)
        field = _build_host_free_field(panels, layout, gen.upvh, norm_box=layout.body_box)

        dmg = object.__new__(plan_mod.DamagePlan)
        dmg._host_free_mesh = True
        dmg.car = car
        dmg.place = place
        dmg.upvh = gen.upvh
        dmg.panels = panels
        dmg.full_field = dmg.ext_field = field
        dmg.forza_box = layout.body_box
        dmg.chassis = (0, 0)
        dmg._host_cache = None
        dmg._assign = {}
        dmg._members = {}
        dmg._grids = {}
        dmg.swinging = set()
        dmg.report = {"panels": {}}
        dmg.independent = None
        dmg.log = lambda *_a: None
        dmg.assignment(car.body, 1)

        self.assertIn(gen.role_to_pair[31], dmg.swinging)

        # LOT_Eleven_56 pattern: cockpit-aligned side panels [-0.69, -0.13] overlap cabin_z
        # while larger front footwell panels [-0.13, +0.44] lie ahead of cabin_z -> both 31
        # and 32 select the cockpit panels rather than opposite ends of the vehicle.
        car_lot = self._build_door_test_body(
            [
                ("body", 0.70, 0.12, 0.36, -0.69, -0.14, 1.0, None),  # +x cockpit door
                ("body", -0.70, 0.10, 0.34, -0.67, -0.13, -1.0, None),  # -x cockpit door (boneDoorRF)
                ("body", 0.70, 0.11, 0.34, -0.13, 0.42, 1.0, None),  # +x front footwell
                ("body", -0.70, 0.10, 0.34, -0.13, 0.44, -1.0, None),  # -x front footwell (larger!)
            ]
        )
        p_lot, pts_lot, _ = hg._detect_doors_and_wings(
            car_lot,
            place,
            Box((-0.80, -0.19, -1.70), (0.80, 0.68, 1.82)),
            1.20,
            -0.97,
            doors=2,
            front_rad=0.31,
            cabin_z=(-0.62, -0.19),
            steer_y=0.30,
        )
        self.assertIn(31, pts_lot)
        self.assertIn(32, pts_lot)
        self.assertAlmostEqual(p_lot[31].lo[2], -0.69, places=4)
        self.assertAlmostEqual(p_lot[32].lo[2], -0.67, places=4)

    def test_doorless_fh4_one_sided_panel_keeps_fallback_and_does_not_swing(self):
        from dataclasses import replace
        from types import SimpleNamespace

        from dsfforza.convert.damage import plan as plan_mod
        from dsfforza.convert.damage.host import host_panels
        from dsfforza.convert.damage.plan_fields import _build_host_free_field

        # RJ_37_Pro2Truck_16 pattern (FH4 doorless car with scene != None and empty door_bones):
        # +x side shell is welded full-length (rejected by length/z bounds), while -x has an
        # unproved fiberglass side panel overlapping cabin_z. Because FH4 authors door_bones on
        # real single-door cars, the missing +x partner keeps its synthetic fallback box so
        # DamagePlan.assignment() does NOT activate a bogus swinging door 32.
        place = SimpleNamespace(dy=0.0, dz=0.0)
        base = _synthetic_layout(doors=2)
        car_rj = self._build_door_test_body(
            [
                ("body_fh4", 1.00, -0.35, 1.00, -2.46, 1.21, 1.0, None),  # +x full-length welded side
                ("body_fh4", -1.00, -0.35, 1.00, -0.61, 1.21, -1.0, None),  # -x split side shell
            ]
        )
        car_rj.name = "SYN_DoorlessFH4"
        car_rj.scene = SimpleNamespace(door_bones=(), panel_groups=None)
        rj_box = Box((-1.17, -0.36, -2.50), (1.17, 1.02, 2.50))
        rj_paint: dict[int, np.ndarray] = {}
        rj_panels, rj_pts, rj_chassis = hg._detect_doors_and_wings(
            car_rj,
            place,
            rj_box,
            1.60,
            -1.37,
            doors=4,
            front_rad=0.45,
            panel_tris_paint=rj_paint,
            cabin_z=(-0.04, 0.39),
            steer_y=0.43,
        )
        self.assertNotIn(31, rj_pts)
        self.assertIn(31, rj_panels)  # synthetic fallback partner retained
        self.assertIn(32, rj_pts)

        rj_map = {r: b for r, b in base.panels.items() if r not in (31, 32, 54, 55)}
        rj_map.update(rj_panels)
        rj_map[38] = rj_box
        rj_tris = {r: pts.reshape(-1, 3, 3) for r, pts in rj_pts.items() if len(pts)}
        if len(rj_chassis):
            rj_tris[38] = rj_chassis.reshape(-1, 3, 3)
        rj_layout = replace(base, body_box=rj_box, panels=rj_map, panel_tris=rj_tris, panel_tris_paint=rj_paint)
        rj_gen = hg.generate_hierarchy(rj_layout, spool_id=304, uid_prefix=b"rj37")
        rj_modl = hg.build_modl_skeleton(rj_gen, kind=0)
        rj_hp = host_panels(rj_gen.upvh, rj_modl)
        rj_field = _build_host_free_field(rj_hp, rj_layout, rj_gen.upvh, norm_box=rj_box)

        dmg_rj = object.__new__(plan_mod.DamagePlan)
        dmg_rj._host_free_mesh = True
        dmg_rj.car = car_rj
        dmg_rj.place = place
        dmg_rj.upvh = rj_gen.upvh
        dmg_rj.panels = rj_hp
        dmg_rj.full_field = dmg_rj.ext_field = rj_field
        dmg_rj.forza_box = rj_box
        dmg_rj.chassis = (0, 0)
        dmg_rj._host_cache = None
        dmg_rj._assign = {}
        dmg_rj._members = {}
        dmg_rj._grids = {}
        dmg_rj.swinging = set()
        dmg_rj.report = {"panels": {}}
        dmg_rj.independent = None
        dmg_rj.log = lambda *_a: None
        dmg_rj.assignment(car_rj.body, 1)

        self.assertNotIn(rj_gen.role_to_pair[32], dmg_rj.swinging)

    def test_proved_fh4_rear_doors_claimed_and_unpainted_wood_door_swings(self):
        from dataclasses import replace
        from types import SimpleNamespace

        from dsfforza.convert.damage import plan as plan_mod
        from dsfforza.convert.damage.host import host_panels
        from dsfforza.convert.damage.plan_fields import _build_host_free_field

        # for_superdeluxewoody_46 + JAG_IPACE_18 pattern:
        # - Painted full-length side sill extending forward to z=+0.90 (previously won
        #   geometry-only rear-door selection over smaller painted rear window frames).
        # - Proved boneDoorLR / boneDoorRR doors carrying a small painted window frame
        #   (< PART_MIN_AREA = 0.15 m^2), a large unpainted wood skin, and a < 0.05 m^2 handle.
        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-0.95, -0.45, -2.20), (0.95, 0.90, 2.25))
        car = self._build_door_test_body(
            [
                # Proved front doors
                ("body_fh4", 0.85, -0.30, 0.65, -0.20, 0.75, 1.0, "boneDoorLF"),
                ("body_fh4", -0.85, -0.30, 0.65, -0.20, 0.75, -1.0, "boneDoorRF"),
                # Full-length painted non-door sills (1.80 m long, large painted area)
                ("body_fh4", 0.82, -0.42, -0.10, -1.10, 0.90, 1.0, None),
                ("body_fh4", -0.82, -0.42, -0.10, -1.10, 0.90, -1.0, None),
                # Proved boneDoorLR (+x, role 54): small painted frame (0.10 m^2) + wood skin (0.56 m^2) + tiny handle (0.01 m^2)
                ("body_fh4", 0.84, 0.55, 0.68, -1.05, -0.25, 1.0, "boneDoorLR"),
                ("dsf_trim_art", 0.84, -0.30, 0.40, -1.05, -0.25, 1.0, "boneDoorLR"),
                ("dsf_trim_art", 0.86, 0.25, 0.30, -0.90, -0.70, 1.0, "boneDoorLR"),
                # Proved boneDoorRR (-x, role 55): matching wood rear door
                ("body_fh4", -0.84, 0.55, 0.68, -1.05, -0.25, -1.0, "boneDoorRR"),
                ("dsf_trim_art", -0.84, -0.30, 0.40, -1.05, -0.25, -1.0, "boneDoorRR"),
                ("dsf_trim_art", -0.86, 0.25, 0.30, -0.90, -0.70, -1.0, "boneDoorRR"),
            ]
        )
        car.name = "SYN_Woody4D"
        car.scene = SimpleNamespace(
            door_bones=("boneDoorLF", "boneDoorRF", "boneDoorLR", "boneDoorRR"),
            panel_groups=None,
        )
        dw_paint: dict[int, np.ndarray] = {}
        dw_panels, dw_pts, chassis_pts = hg._detect_doors_and_wings(
            car,
            place,
            body_box,
            1.38,
            -1.32,
            doors=4,
            front_rad=0.33,
            rear_rad=0.33,
            panel_tris_paint=dw_paint,
            cabin_z=(0.02, 0.45),
            steer_y=0.20,
        )
        # Proved rear doors claim painted frame + wood skin + <0.05 m^2 handle (6 tris = 18 pts each),
        # while the full-length painted sills remain on chassis (38).
        self.assertIn(54, dw_pts)
        self.assertIn(55, dw_pts)
        self.assertEqual(len(dw_pts[54]), 18)
        self.assertEqual(len(dw_pts[55]), 18)
        self.assertEqual(dw_paint[54].tolist(), [True, True, False, False, False, False])
        self.assertEqual(dw_paint[55].tolist(), [True, True, False, False, False, False])
        self.assertAlmostEqual(dw_panels[54].hi[0], 0.86, places=4)
        self.assertAlmostEqual(dw_panels[54].hi[2], -0.25, places=4)
        self.assertAlmostEqual(dw_panels[55].lo[0], -0.86, places=4)
        self.assertAlmostEqual(dw_panels[55].hi[2], -0.25, places=4)
        # Sills stay in chassis_pts (4 tris = 12 pts)
        self.assertEqual(len(chassis_pts), 12)
        self.assertEqual(dw_paint[38].tolist(), [True, True, True, True])

        base = _synthetic_layout(doors=4)
        panels_map = dict(base.panels)
        panels_map.update(dw_panels)
        panels_map[38] = body_box
        panel_tris = {r: pts.reshape(-1, 3, 3) for r, pts in dw_pts.items() if len(pts)}
        panel_tris[38] = chassis_pts.reshape(-1, 3, 3)
        layout = replace(base, body_box=body_box, panels=panels_map, panel_tris=panel_tris, panel_tris_paint=dw_paint)
        gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"wdy4")
        fm = hg.build_modl_skeleton(gen, kind=0)
        im = hg.build_modl_skeleton(gen, kind=1)
        em = hg.build_modl_skeleton(gen, kind=2)
        self.assertEqual(
            hg.validate_invariants(gen.upvh, full_modl=fm, int_modl=im, ext_modl=em, strict_modl=True),
            [],
        )
        panels = host_panels(gen.upvh, fm)
        field = _build_host_free_field(panels, layout, gen.upvh, norm_box=body_box)
        dmg = object.__new__(plan_mod.DamagePlan)
        dmg._host_free_mesh = True
        dmg.car = car
        dmg.place = place
        dmg.upvh = gen.upvh
        dmg.panels = panels
        dmg.full_field = dmg.ext_field = field
        dmg.forza_box = body_box
        dmg.chassis = (0, 0)
        dmg._host_cache = None
        dmg._assign = {}
        dmg._members = {}
        dmg._grids = {}
        dmg.swinging = set()
        dmg.report = {"panels": {}}
        dmg.independent = None
        dmg.log = lambda *_a: None
        dmg.assignment(car.body, 1)

        self.assertIn(gen.role_to_pair[54], dmg.swinging)
        self.assertIn(gen.role_to_pair[55], dmg.swinging)

    def test_unclaimed_small_proved_door_pieces_and_unproved_van_stay_clean(self):
        from types import SimpleNamespace

        # 1. Post-#1396 FOR_Transit_65 van pattern (non-side rear tailgates rejected by
        #    fh4_doors.door_bindings -> unboned): unpainted front cab doors (31/32) and
        #    right cargo door (53) are claimed without emitting 54/55.
        place = SimpleNamespace(dy=0.0, dz=0.0)
        van_box = Box((-1.02, -0.46, -2.83), (1.02, 1.31, 2.80))
        car_van = self._build_door_test_body(
            [
                ("dsf_trim_art", 0.98, -0.25, 0.35, 0.42, 1.46, 1.0, None),
                ("dsf_trim_art", -0.98, -0.25, 0.35, 0.42, 1.46, -1.0, None),
                ("dsf_trim_art", -0.99, -0.24, 0.35, -0.40, 0.41, -1.0, None),
                ("dsf_trim_art", 0.90, -0.20, 0.80, -2.75, -2.10, 1.0, None),
                ("dsf_trim_art", -0.90, -0.20, 0.80, -2.75, -2.10, -1.0, None),
            ]
        )
        dw_paint: dict[int, np.ndarray] = {}
        panels, pts, chassis_pts = hg._detect_doors_and_wings(
            car_van,
            place,
            van_box,
            1.83,
            -1.60,
            doors=2,
            has_side_doors=True,
            front_rad=0.37,
            rear_rad=0.37,
            panel_tris_paint=dw_paint,
            cabin_z=(0.65, 1.08),
        )
        self.assertNotIn(54, panels)
        self.assertNotIn(55, panels)
        self.assertIn(31, pts)
        self.assertIn(32, pts)
        self.assertIn(53, pts)
        self.assertEqual(len(chassis_pts), 12)
        self.assertFalse(dw_paint[38].any())

        # 2. Unclaimed <0.05 m^2 proved front-door pieces (e.g. doors=0) must not leak
        #    into chassis_pts or flip has_body_paint.
        car_d0 = self._build_door_test_body(
            [
                ("dsf_trim_art", 0.90, -0.20, 0.80, -1.00, 0.00, 1.0, "boneDoorLF"),
                ("body_fh4", 0.92, 0.15, 0.20, -0.50, -0.35, 1.0, "boneDoorLF"),  # 0.0075 m^2 painted
            ]
        )
        d0_paint: dict[int, np.ndarray] = {}
        p0, pts0, ch0 = hg._detect_doors_and_wings(
            car_d0, place, van_box, 1.83, -1.60, doors=0, panel_tris_paint=d0_paint
        )
        self.assertNotIn(31, p0)
        self.assertNotIn(31, pts0)
        self.assertEqual(len(ch0), 6)  # only the >=0.05 m^2 piece
        self.assertFalse(d0_paint[38].any())

    @staticmethod
    def _make_hf_damage_plan(car, place, gen, layout, body_box):
        from types import SimpleNamespace

        from dsfforza.convert.damage import plan as plan_mod
        from dsfforza.convert.damage.host import host_panels
        from dsfforza.convert.damage.plan_fields import _build_host_free_field

        fm = hg.build_modl_skeleton(gen, kind=0)
        panels = host_panels(gen.upvh, fm)
        field = _build_host_free_field(panels, layout, gen.upvh, norm_box=body_box)
        dmg = object.__new__(plan_mod.DamagePlan)
        dmg.__dict__.update(
            _host_free_mesh=True,
            car=car,
            place=place,
            upvh=gen.upvh,
            panels=panels,
            full_field=field,
            ext_field=field,
            forza_box=body_box,
            forza_hull_box=body_box,
            chassis=(0, 0),
            _host_cache=None,
            _assign={},
            _members={},
            _grids={},
            _finest_spans={},
            swinging=set(),
            report={"panels": {}},
            independent=None,
            opts=SimpleNamespace(hull=False),
            boxes={},
            log=lambda *_a: None,
        )
        return dmg

    def test_asymmetric_three_door_single_proved_rear_door_and_van_suppression(self):
        from dataclasses import replace
        from types import SimpleNamespace

        from dsfforza.convert import fh4_doors, fh4_glass
        from dsfforza.formats import carbin

        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-0.92, -0.45, -2.20), (0.92, 0.80, 2.25))

        # HYU_VelosterN_19 / VW_DoubleCab_61 asymmetric 3-door pattern (doors=2):
        # proved boneDoorLF (31), boneDoorRF (32), boneDoorRR (55), plus a disjoint +x
        # bed/quarter panel that must NOT fabricate a phantom left rear door 54.
        car_3d = self._build_door_test_body(
            [
                ("body_fh4", 0.88, -0.30, 0.55, -0.45, 0.90, 1.0, "boneDoorLF"),
                ("body_fh4", -0.88, -0.30, 0.55, -0.15, 0.90, -1.0, "boneDoorRF"),
                ("body_fh4", -0.88, -0.30, 0.55, -1.05, -0.16, -1.0, "boneDoorRR"),
                ("body_fh4", 0.88, -0.20, 0.30, 0.95, 1.30, 1.0, None),
            ]
        )
        rr_glass_origin = fh4_glass.DoorDraw(0, "p", 0, "InteriorWindows", "glassrrint", "car_window", "boneDoorRR", ())
        rr_glass_verts = [
            carbin.Vertex((0.86, y, z), (0.0, 0.0), (0.0, 0.0), (-1.0, 0.0, 0.0))
            for y, z in ((0.20, 0.25), (0.20, 0.95), (0.50, 0.95), (0.50, 0.25))
        ]
        rr_glass_sec = carbin.Section(
            "glassRR",
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0),
            rr_glass_verts,
            [],
            [fh4_glass.DoorSection("window", 1, 4, (0.0, 1.0, 0.0, 1.0) * 2, [0, 1, 2, 0, 2, 3], rr_glass_origin)],
        )
        hinge_55 = fh4_doors.DoorHinge(pivot=(0.86, 0.20, 0.16), axis=(0.0, 1.0, 0.0))
        car_3d.name = "SYN_Veloster3D"
        car_3d.scene = SimpleNamespace(
            door_bones=("boneDoorLF", "boneDoorRF", "boneDoorRR"),
            door_hinges={55: hinge_55},
            cockpit=[rr_glass_sec],
            panel_groups=None,
        )
        dw_paint: dict[int, np.ndarray] = {}
        dw_panels, dw_pts, chassis_pts = hg._detect_doors_and_wings(
            car_3d,
            place,
            body_box,
            1.38,
            -1.32,
            doors=2,
            front_rad=0.33,
            rear_rad=0.33,
            panel_tris_paint=dw_paint,
            cabin_z=(0.05, 0.48),
            steer_y=0.25,
        )
        self.assertIn(55, dw_pts)
        self.assertNotIn(54, dw_panels)

        base = _synthetic_layout(doors=2)
        panels_map = {r: b for r, b in base.panels.items() if r not in (31, 32, 54, 55)} | dw_panels | {38: body_box}
        panel_tris = {r: pts.reshape(-1, 3, 3) for r, pts in dw_pts.items() if len(pts)}
        if len(chassis_pts):
            panel_tris[38] = chassis_pts.reshape(-1, 3, 3)
        layout = replace(base, body_box=body_box, panels=panels_map, panel_tris=panel_tris, panel_tris_paint=dw_paint)
        gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=b"vel3")
        fm = hg.build_modl_skeleton(gen, kind=0)
        im = hg.build_modl_skeleton(gen, kind=1)
        em = hg.build_modl_skeleton(gen, kind=2)
        self.assertEqual(hg.validate_invariants(gen.upvh, full_modl=fm, int_modl=im, ext_modl=em, strict_modl=True), [])
        self.assertIn(55, gen.role_to_pair)
        self.assertNotIn(54, gen.role_to_pair)

        dmg = self._make_hf_damage_plan(car_3d, place, gen, layout, body_box)
        dmg.assignment(car_3d.body, 1)

        pair_55 = gen.role_to_pair[55]
        self.assertIn(pair_55, dmg.swinging)
        self.assertIsNone(dmg._partner(pair_55))
        self.assertEqual(fh4_doors.swinging_doors(dmg, car_3d.scene.door_bones).get("boneDoorRR"), pair_55)
        skin: dict[str, bytes] = {}
        fh4_doors.cabin_door_glass(dmg, car_3d, skin)
        self.assertEqual(skin.get("glassRR"), bytes((*pair_55, 0, 1)))
        h0 = upvh.parse(gen.upvh)
        rec_55 = next(r for r in h0.records if r.type == 1 and r.role == 55)
        self.assertEqual(fh4_doors.active_door_hinge(dmg, rec_55, pair_55), hinge_55)
        patched = bytearray(gen.upvh)
        struct.pack_into("<3f", patched, h0.offsets["hinges"] + rec_55.hinge * 0x30, -0.86, 0.20, -0.16)
        struct.pack_into("<3f", patched, h0.offsets["hinges"] + rec_55.hinge * 0x30 + 0x10, 0.0, 1.0, 0.0)
        fin = hg.finalize_host_free_upvh(bytes(patched), dmg, gen)
        got_piv = struct.unpack_from("<3f", upvh.parse(fin).table("hinges")[rec_55.hinge], 0)
        for a, b in zip(got_piv, (-0.86, 0.20, -0.16), strict=True):
            self.assertAlmostEqual(a, b, places=5)

    def test_asymmetric_rear_door_van_suppression_mirror_lr_and_aligned_partner(self):
        from types import SimpleNamespace

        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-0.92, -0.45, -2.20), (0.92, 0.80, 2.25))

        # 1. VW_Type2_63 van pattern (doors=2, has_side_doors=True, proved boneDoorRR):
        #    role 55 claims boneDoorRR, 54 is omitted, and 52/53 van side doors are suppressed
        #    so the adjacent unboned front cargo leaf (boneDoorRM) does not become a bogus 53.
        van_box = Box((-0.90, -0.50, -2.00), (0.90, 1.00, 2.20))
        car_type2 = self._build_door_test_body(
            [
                ("body_fh4", 0.85, -0.30, 0.85, 0.92, 2.00, 1.0, "boneDoorLF"),
                ("body_fh4", -0.85, -0.30, 0.85, 0.92, 2.00, -1.0, "boneDoorRF"),
                ("body_fh4", -0.83, -0.30, 0.75, -0.32, 0.30, -1.0, "boneDoorRR"),
                ("body_fh4", -0.83, -0.30, 0.28, 0.31, 0.90, -1.0, None),  # adjacent unboned RM leaf
            ]
        )
        p_t2, pts_t2, ch_t2 = hg._detect_doors_and_wings(
            car_type2,
            place,
            van_box,
            1.32,
            -1.08,
            doors=2,
            has_side_doors=True,
            front_rad=0.33,
            rear_rad=0.33,
            cabin_z=(1.05, 1.50),
        )
        self.assertIn(55, pts_t2)
        self.assertNotIn(54, p_t2)
        self.assertNotIn(52, p_t2)
        self.assertNotIn(53, p_t2)
        self.assertGreater(len(ch_t2), 0)  # unboned RM leaf stays on chassis

        # 3. Mirror-symmetric single proved boneDoorLR (role 54) on doors=2 omits 55.
        car_lr = self._build_door_test_body(
            [
                ("body_fh4", 0.88, -0.30, 0.55, -0.15, 0.90, 1.0, "boneDoorLF"),
                ("body_fh4", -0.88, -0.30, 0.55, -0.45, 0.90, -1.0, "boneDoorRF"),
                ("body_fh4", 0.88, -0.30, 0.55, -1.05, -0.16, 1.0, "boneDoorLR"),
            ]
        )
        p_lr, pts_lr, _ = hg._detect_doors_and_wings(
            car_lr, place, body_box, 1.38, -1.32, doors=2, front_rad=0.33, rear_rad=0.33
        )
        self.assertIn(54, pts_lr)
        self.assertNotIn(55, p_lr)

        # 4. AUD_RS7_13 pattern (doors=2 fallback with proved boneDoorRR + aligned unproved +x
        #    left rear door): claims 55 verbatim and recovers aligned partner 54.
        car_rs7 = self._build_door_test_body(
            [
                ("body_fh4", 0.90, -0.35, 0.25, -0.12, 1.00, 1.0, None),
                ("body_fh4", -0.90, -0.35, 0.25, -0.12, 1.00, -1.0, "boneDoorRF"),
                ("body_fh4", 0.90, -0.35, 0.25, -1.12, -0.10, 1.0, None),
                ("body_fh4", -0.90, -0.35, 0.25, -1.12, -0.10, -1.0, "boneDoorRR"),
            ]
        )
        p_rs7, pts_rs7, _ = hg._detect_doors_and_wings(
            car_rs7, place, body_box, 1.55, -1.34, doors=2, front_rad=0.35, rear_rad=0.35, cabin_z=(0.05, 0.50)
        )
        self.assertIn(54, pts_rs7)
        self.assertIn(55, pts_rs7)
        self.assertIn(54, p_rs7)
        self.assertIn(55, p_rs7)

    def test_single_proved_fh4_rear_door_aligns_or_omits_partner(self):
        from types import SimpleNamespace

        place = SimpleNamespace(dy=0.0, dz=0.0)
        body_box = Box((-0.95, -0.40, -2.20), (0.95, 0.70, 2.20))

        # 1. Proved boneDoorLR (+x) with disjoint forward -x panel -> 54 claimed, 55 omitted.
        car_disjoint = self._build_door_test_body(
            [
                ("body_fh4", 0.90, -0.15, 0.45, -1.15, -0.25, 1.0, "boneDoorLR"),
                ("body_fh4", -0.90, -0.15, 0.45, -0.20, 0.30, -1.0, None),
            ]
        )
        p_disj, pts_disj, _ = hg._detect_doors_and_wings(
            car_disjoint, place, body_box, 1.30, -1.30, doors=4, front_rad=0.33, rear_rad=0.33
        )
        self.assertIn(54, pts_disj)
        self.assertNotIn(55, pts_disj)
        self.assertNotIn(55, p_disj)

        # 2. Proved boneDoorLR (+x) with aligned unproved -x rear door -> both 54 and 55 claimed.
        car_match = self._build_door_test_body(
            [
                ("body_fh4", 0.90, -0.15, 0.45, -1.15, -0.25, 1.0, "boneDoorLR"),
                ("body_fh4", -0.90, -0.15, 0.45, -1.10, -0.25, -1.0, None),
            ]
        )
        _, pts_match, _ = hg._detect_doors_and_wings(
            car_match, place, body_box, 1.30, -1.30, doors=4, front_rad=0.33, rear_rad=0.33
        )
        self.assertIn(54, pts_match)
        self.assertIn(55, pts_match)


class VanillaAndCacheValidation(unittest.TestCase):
    def test_role_templates_266_match_live_vanilla_desanne(self):
        vanilla = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
        if not vanilla.exists():
            self.skipTest("vanilla dngvehicles.sp not present")
        from dsfforza.formats.chnk import read_chunk
        from dsfforza.formats.vehicle_mesh import child, payload

        with vanilla.open("rb") as f:
            root = read_chunk(f, 0)
            kinds = upvh.entries_for(f, root.entries, 266, None)
            data = payload(f, child(child(kinds[0], "NONR"), "UPVH"))
        live = hg.load_role_templates_from_upvh(data)
        h_live = upvh.parse(data)
        hinges_live = h_live.table("hinges")
        for role, rt in live.items():
            ref = hg.ROLE_TEMPLATES_266[role]
            for fld in (
                "record_type",
                "slotted",
                "can_detach",
                "has_mirror",
                "has_hinge",
                "has_body",
                "has_collision",
                "pdl_shape",
                "has_lod_link",
                "lod_link_interior",
            ):
                self.assertEqual(getattr(rt, fld), getattr(ref, fld), f"role {role} {fld}")
            for a, b in zip(rt.hinge_axis, ref.hinge_axis, strict=True):
                self.assertAlmostEqual(a, b, places=4, msg=f"role {role} hinge_axis")
        # Confirmed-static hinge_defaults match live 266 Desanne on every hinged record.
        for r in h_live.records:
            if r.hinge < 0 or r.role not in live:
                continue
            lim, par = struct.unpack_from("<2f", hinges_live[r.hinge], 0x20)
            want_lim, want_par = hg.hinge_defaults(r.role, record_type=r.type)
            self.assertAlmostEqual(lim, want_lim, places=3, msg=f"role {r.role} hinge_limit")
            self.assertAlmostEqual(par, want_par, places=3, msg=f"role {r.role} hinge_param")

    def test_cached_diverse_forza_body_classes(self):
        cache = REPO / "out" / "cache"
        samples = [
            ("fh1", "NIS_370Z_10", 2, False),
            ("fh1", "BMW_M5_12", 4, False),
            ("fh1", "VW_GolfR_10", 2, False),
            ("fh1", "CHE_Express2500Cargo_05", 2, False),
            ("fm4", "SHE_Cobra427_65", 2, True),
            ("fm4", "AUD_2_R15TDI_09", 2, True),
            ("fh1", "FER_F40_87", 2, False),
        ]
        found = [(g, n, d, ot) for g, n, d, ot in samples if (cache / g / n).is_dir()]
        if not found:
            self.skipTest("no cached Forza sample cars present")
        from dsfforza.convert.forza2dsf import Placement, car_dims, load_car

        for game, name, want_doors, want_open_top in found:
            with self.subTest(car=f"{game}/{name}"):
                car = load_car(cache / game / name, name)
                dims = car_dims(car, fit_arches=False)
                place = Placement(dy=-0.3984 + dims.radius - dims.ride_height, dz=0.1155 + dims.mid_z)
                layout = hg.detect_layout(car, dims, place)
                self.assertEqual(layout.doors, want_doors)
                self.assertEqual(layout.open_top, want_open_top)
                seed = hashlib.sha1(f"test:{game}:{name}".encode()).digest()[:4]
                gen = hg.generate_hierarchy(layout, spool_id=304, uid_prefix=seed)
                fm = hg.build_modl_skeleton(gen, kind=0)
                im = hg.build_modl_skeleton(gen, kind=1)
                em = hg.build_modl_skeleton(gen, kind=2)
                self.assertEqual(
                    hg.validate_invariants(gen.upvh, full_modl=fm, int_modl=im, ext_modl=em, strict_modl=True),
                    [],
                )

    def test_cached_headlight_mirror_and_shared_wheel_regressions(self):
        cache = REPO / "out" / "cache"
        if not cache.is_dir():
            self.skipTest("no cached Forza cars present")
        from dsfforza.convert.forza2dsf import Placement, car_dims, load_car

        def _layout(game: str, name: str):
            folder = cache / game / name
            if not folder.is_dir():
                return None
            car = load_car(folder, name)
            dims = car_dims(car, fit_arches=False)
            place = Placement(dy=-0.3984 + dims.radius - dims.ride_height, dz=0.1155 + dims.mid_z)
            return hg.detect_layout(car, dims, place)

        # Merged both-sides + front/rear glassLHL must split cleanly into 50 (+x) and 51 (-x).
        for name in ("CHE_Express2500Cargo_05", "BUS_TOUR_12", "DOD_Durango_99"):
            lay = _layout("fh1", name)
            if lay is None:
                continue
            self.assertIn(50, lay.panels, name)
            self.assertIn(51, lay.panels, name)
            self.assertGreater(lay.panels[50].lo[0], 0.4, name)
            self.assertLess(lay.panels[51].hi[0], -0.4, name)
            self.assertGreater(lay.panels[50].lo[2], lay.body_box.centre[2], name)
            self.assertGreater(lay.panels[51].lo[2], lay.body_box.centre[2], name)

        # Origin-dummy headlight placeholders must not emit phantom headlight panels.
        for name in ("AUD_A4Avant_04", "KEN_T440_12", "TOY_Camry_07"):
            lay = _layout("fh1", name)
            if lay is None:
                continue
            self.assertNotIn(50, lay.panels, name)
            self.assertNotIn(51, lay.panels, name)

        # Centreline interior mirror on MAZ_MX5SL_10 must not be classified as exterior mirror 40.
        lay_mx5 = _layout("fh1", "MAZ_MX5SL_10")
        if lay_mx5 is not None:
            self.assertNotIn(40, lay_mx5.panels)
            self.assertNotIn(41, lay_mx5.panels)

        # Shared rear wheel (split_rear_wheel=False) uses front_tyre for hub_y_r and cylinder PDL.
        lay_rs3 = _layout("fm4", "AUD_RS3_11")
        if lay_rs3 is not None:
            self.assertFalse(lay_rs3.split_rear_wheel)
            self.assertEqual(lay_rs3.rear_tyre, lay_rs3.front_tyre)
            self.assertAlmostEqual(lay_rs3.wheel_hubs[27][1], lay_rs3.wheel_hubs[29][1], places=6)

        # #1354: front doors align longitudinally on DS4 & Express, preserve asymmetric Veloster,
        # and do not claim mismatched under-floor luggage bays on BUS_TOUR_12.
        lay_ds4 = _layout("fm4", "CIT_DS4_11")
        if lay_ds4 is not None:
            self.assertIn(31, lay_ds4.panel_points)
            self.assertIn(32, lay_ds4.panel_points)
            self.assertAlmostEqual(lay_ds4.panels[31].lo[2], lay_ds4.panels[32].lo[2], places=2)
            self.assertAlmostEqual(lay_ds4.panels[31].hi[2], lay_ds4.panels[32].hi[2], places=2)
            self.assertGreater(lay_ds4.panels[32].centre[2], 0.0)

        lay_exp = _layout("fh1", "CHE_Express2500Cargo_05")
        if lay_exp is not None:
            self.assertIn(31, lay_exp.panel_points)
            self.assertIn(32, lay_exp.panel_points)
            self.assertAlmostEqual(lay_exp.panels[31].lo[2], lay_exp.panels[32].lo[2], places=2)
            self.assertAlmostEqual(lay_exp.panels[31].hi[2], lay_exp.panels[32].hi[2], places=2)
            self.assertGreater(lay_exp.panels[31].centre[2], 0.5)

        lay_bus = _layout("fh1", "BUS_TOUR_12")
        if lay_bus is not None:
            self.assertNotIn(31, lay_bus.panel_points)
            self.assertNotIn(32, lay_bus.panel_points)

        lay_vel = _layout("fm4", "HYU_Veloster_12")
        if lay_vel is not None:
            self.assertIn(31, lay_vel.panel_points)
            self.assertIn(32, lay_vel.panel_points)
            self.assertAlmostEqual(lay_vel.panels[31].hi[2], lay_vel.panels[32].hi[2], places=2)
            self.assertLess(lay_vel.panels[31].lo[2], lay_vel.panels[32].lo[2] - 0.15)

    def test_install_host_free_hierarchy_builds_clean_skeleton_and_role_124_field(self):
        vanilla = REPO / "out" / "vanilla" / "Install" / "dngvehicles.sp"
        car_dir = REPO / "out" / "cache" / "fh1" / "MCL_MP412C_11"
        if not vanilla.exists() or not car_dir.is_dir():
            self.skipTest("vanilla archive or cached MCL_MP412C_11 not present")
        from dsfforza.build import clone_vehicle
        from dsfforza.convert.damage.plan import DamagePlan
        from dsfforza.convert.forza2dsf import Placement, car_dims, load_car
        from dsfforza.formats.chnk import read_chunk
        from dsfforza.formats.vehicle_mesh import child, payload

        car = load_car(car_dir, "MCL_MP412C_11")
        dims = car_dims(car, fit_arches=False)
        place = Placement(dy=-0.3984 + dims.radius - dims.ride_height, dz=0.1155 + dims.mid_z)
        with vanilla.open("rb") as stream:
            root = read_chunk(stream, 0)
            clones = clone_vehicle.make_clones(stream, root.entries, 266, 304, "MCL_MP412C_11")
            full, interior, exterior = clones
            gen = hg.install_host_free_hierarchy(
                stream,
                full,
                exterior,
                interior,
                car,
                dims,
                place,
                uid_prefix=b"mclt",
                log=lambda *_a: None,
            )
            u = payload(stream, child(child(full, "NONR"), "UPVH"))
            fm = payload(stream, child(child(full, "NONR"), "MODL"))
            im = payload(stream, child(child(interior, "NONR"), "MODL"))
            em = payload(stream, child(child(exterior, "NONR"), "MODL"))
            self.assertEqual(hg.validate_invariants(u, full_modl=fm, int_modl=im, ext_modl=em, strict_modl=True), [])
            # Full/exterior MODL skeletons carry zero donor LOD geometry; DamagePlan builds
            # its assignment field directly from gen.layout (including active-aero role 124).
            self.assertIn(124, gen.role_to_pair)
            dmg = DamagePlan(
                stream,
                full,
                exterior,
                car,
                place,
                interior=interior,
                host_free_layout=gen.layout,
                log=lambda *_a: None,
            )
            self.assertIn(gen.role_to_pair[124], dmg.full_field.by_pair)
            self.assertIn((0, 0), dmg.full_field.by_pair)

    def test_fh4_lid_and_gullwing_hinges_propagate_through_generate_and_finalize(self):
        from types import SimpleNamespace

        from dsfforza.convert import fh4_doors

        layout = _synthetic_layout(doors=2, has_bonnet=True, has_boot=True)
        # Front-hinged hood (+X at front nose), rear-hinged clamshell (-X at rear),
        # and gullwing LF door (+Z at roof edge).
        layout.panel_hinges = {
            4: ((0.0, 0.45, 2.15), (1.0, 0.0, 0.0)),
            5: ((0.0, 0.55, -2.10), (-1.0, 0.0, 0.0)),
            31: ((0.20, 0.72, 0.20), (0.0, 0.0, 1.0)),
        }
        gen = hg.generate_hierarchy(layout, spool_id=311, uid_prefix=b"fh4h")
        self.assertEqual(hg.validate_invariants(gen.upvh), [])
        h = upvh.parse(gen.upvh)
        hinges = h.table("hinges")
        by_role = {r.role: r for r in h.records if r.type == 1}

        # Verify generated UPVH carries exact 3D pivots, axes, vanilla limits/params, and matching +0x10 axis bits.
        for role, want_piv, want_ax, want_bit in (
            (4, (0.0, 0.45, 2.15), (1.0, 0.0, 0.0), upvh.HINGE_AXIS_BITS["+X"]),
            (5, (0.0, 0.55, -2.10), (-1.0, 0.0, 0.0), upvh.HINGE_AXIS_BITS["-X"]),
            (31, (0.20, 0.72, 0.20), (0.0, 0.0, 1.0), upvh.HINGE_AXIS_BITS["+Z"]),
        ):
            rec = by_role[role]
            got_piv = struct.unpack_from("<3f", hinges[rec.hinge], 0)
            got_ax = struct.unpack_from("<3f", hinges[rec.hinge], 0x10)
            got_lim, got_par = struct.unpack_from("<2f", hinges[rec.hinge], 0x20)
            np.testing.assert_allclose(got_piv, want_piv, atol=1e-5)
            np.testing.assert_allclose(got_ax, want_ax, atol=1e-5)
            self.assertEqual((upvh.read_record_flags(rec.raw) >> 16) & 0x3F, want_bit)
            self.assertEqual((got_lim, got_par), tuple(float(np.float32(v)) for v in hg.hinge_defaults(role)))

        # Verify finalize_host_free_upvh preserves active FH4 lid & door hinges instead of resetting to box fallback.
        place = SimpleNamespace(point=lambda p: (-p[0], p[1], -p[2]))
        scene = SimpleNamespace(
            door_hinges={
                4: fh4_doors.DoorHinge((0.0, 0.45, -2.15), (-1.0, 0.0, 0.0)),
                5: fh4_doors.DoorHinge((0.0, 0.55, 2.10), (1.0, 0.0, 0.0)),
                31: fh4_doors.DoorHinge((-0.20, 0.72, -0.20), (0.0, 0.0, -1.0)),
            },
            door_bones=frozenset({"boneDoorLF"}),
        )
        pairs = {r: (by_role[r].slot, by_role[r].model) for r in (4, 5, 31)}
        panels_map = {r: SimpleNamespace(pair=pairs[r], record=by_role[r], role=r) for r in (4, 5, 31)}
        dmg = SimpleNamespace(
            independent=None,
            opts=SimpleNamespace(hull=False),
            boxes={},
            panels={pairs[r]: panels_map[r] for r in (4, 5, 31)},
            panels_with=lambda roles: [panels_map[r] for r in roles if r in panels_map],
            swinging={pairs[31]},
            upvh=gen.upvh,
            place=place,
            car=SimpleNamespace(scene=scene),
            forza_hull_box=layout.body_box,
        )
        fin = hg.finalize_host_free_upvh(gen.upvh, dmg, gen)
        self.assertEqual(hg.validate_invariants(fin), [])
        hf = upvh.parse(fin)
        f_hinges = hf.table("hinges")
        f_by_role = {r.role: r for r in hf.records if r.type == 1}
        np.testing.assert_allclose(
            struct.unpack_from("<3f", f_hinges[f_by_role[4].hinge], 0), (0.0, 0.45, 2.15), atol=1e-5
        )
        np.testing.assert_allclose(
            struct.unpack_from("<3f", f_hinges[f_by_role[4].hinge], 0x10), (1.0, 0.0, 0.0), atol=1e-5
        )
        np.testing.assert_allclose(
            struct.unpack_from("<3f", f_hinges[f_by_role[5].hinge], 0), (0.0, 0.55, -2.10), atol=1e-5
        )
        np.testing.assert_allclose(
            struct.unpack_from("<3f", f_hinges[f_by_role[5].hinge], 0x10), (-1.0, 0.0, 0.0), atol=1e-5
        )
        np.testing.assert_allclose(
            struct.unpack_from("<3f", f_hinges[f_by_role[31].hinge], 0), (0.20, 0.72, 0.20), atol=1e-5
        )
        np.testing.assert_allclose(
            struct.unpack_from("<3f", f_hinges[f_by_role[31].hinge], 0x10), (0.0, 0.0, 1.0), atol=1e-5
        )

    def test_detect_fh4_panel_hinges_guards_non_dict_mock_scene(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        place = SimpleNamespace(point=lambda p: (-p[0], p[1], -p[2]))
        panels = {4: Box((-0.7, 0.3, 0.9), (0.7, 0.6, 2.0))}
        self.assertEqual(hg._detect_fh4_panel_hinges(Mock(), place, panels), {})
        self.assertEqual(hg._detect_fh4_panel_hinges(SimpleNamespace(scene=Mock()), place, panels), {})
