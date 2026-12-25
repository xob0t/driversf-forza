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

    def test_fallback_aabb_panel_uses_identity_body_rot(self):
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
        # Supplying a custom PDL keeps the template's tilted body_rot by default.
        ov = hg.PanelOverride(pdl_model=hg.make_box_pdl((0.5, 0.1, 0.5)))
        gen_ov = hg.generate_hierarchy(layout, spool_id=342, uid_prefix=b"tilt", overrides={4: ov})
        h_ov = upvh.parse(gen_ov.upvh)
        bonnet = next(r for r in h_ov.records if r.type == 1 and r.role == 4)
        rot_ov = struct.unpack_from("<12f", h_ov.table("bodies")[bonnet.body], 0)
        for a, b in zip(rot_ov, hg._BONNET_ROT_266, strict=True):
            self.assertAlmostEqual(a, b, places=5)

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
            for fld in ("hinge_limit", "hinge_param", "mass"):
                self.assertAlmostEqual(getattr(rt, fld), getattr(ref, fld), places=3, msg=f"role {role} {fld}")
            for fld in ("hinge_axis", "body_rot", "default_half_extents"):
                for a, b in zip(getattr(rt, fld), getattr(ref, fld), strict=True):
                    self.assertAlmostEqual(a, b, places=4, msg=f"role {role} {fld}")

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
        lay_rs3 = _layout("fh1", "AUD_RS3_11")
        if lay_rs3 is not None:
            self.assertFalse(lay_rs3.split_rear_wheel)
            self.assertEqual(lay_rs3.rear_tyre, lay_rs3.front_tyre)
            self.assertAlmostEqual(lay_rs3.wheel_hubs[27][1], lay_rs3.wheel_hubs[29][1], places=6)
